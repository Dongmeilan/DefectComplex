from pathlib import Path
import tempfile
import unittest

from defectcomplex.coverage import coverage_evidence, parse_jacoco_source_lines


XML = """<?xml version="1.0" encoding="UTF-8"?>
<report name="fixture">
  <package name="demo">
    <sourcefile name="Calculator.java">
      <line nr="4" mi="2" ci="0" mb="1" cb="0"/>
      <line nr="5" mi="0" ci="3" mb="0" cb="0"/>
      <line nr="6" mi="1" ci="0" mb="0" cb="0"/>
      <line nr="8" mi="0" ci="0" mb="0" cb="0"/>
    </sourcefile>
  </package>
</report>
"""


class CoverageTests(unittest.TestCase):
    def test_jacoco_instruction_intersection_controls_denominator(self):
        with tempfile.TemporaryDirectory() as temp:
            xml = Path(temp) / "jacoco.xml"
            xml.write_text(XML, encoding="utf-8")
            instructions, covered = parse_jacoco_source_lines(
                xml, package="demo", source_filename="Calculator.java"
            )
            evidence = coverage_evidence(
                lexical_changed_lines=[4, 5, 6, 8, 9],
                instruction_lines=instructions,
                covered_lines=covered,
            )
        self.assertEqual(evidence.effective_changed_lines, [4, 5, 6])
        self.assertEqual(evidence.covered_effective_lines, [5])
        self.assertEqual(evidence.mcc, 1 / 3)


if __name__ == "__main__":
    unittest.main()

