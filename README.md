# DefectComplex

DefectComplex adapts the complex-change collection pipeline in
`E:\homework\homework2` to Defects4J.  It screens real repairs at **method
level** and prepares causally isolated `V_ref` / `V_fault(m)` workspaces for
subsequent A/B/C coding-agent experiments.

## Final screening policy

A method sample is admitted only when all applicable gates pass:

1. **Supported change type**: method addition, signature modification, local
   behavioral change, or dependency-invocation change.
2. **Effective repair size**: at least four fixed-side changed lines that also
   contain JaCoCo instructions.
3. **Visible-old-test coverage gap**: the genuine pre-fix tests cover less than
   60% of those effective lines when run against the fixed production code.
4. **Behavioral substance**: the Defects4J bug is reproducible and the isolated
   target-method reversion changes observable behavior.

The implementation additionally enforces:

- coverage denominator = `fixed changed lines ∩ JaCoCo instruction lines`;
- test visibility is determined from the real pre-fix revision, not from the
  contents of Defects4J's synthesized `<id>b` checkout;
- a genuine old trigger test remains visible; if it already exposes the bug,
  the sample is rejected instead of hiding that test;
- each multi-method repair is split into independent method samples;
- method-level attribution uses `V_fault(m)`: start from the fixed revision and
  revert only target method `m` to its buggy implementation;
- fixed/new tests, trigger metadata, the repair patch, and the fixed behavior
  are withheld from the Agent whenever they were unavailable before the fix.

See [docs/GATING_PROTOCOL.md](docs/GATING_PROTOCOL.md) for the full protocol.

## Requirements

- Defects4J 3.x initialized and on `PATH` (Java 11 and the timezone required by
  Defects4J);
- Python 3.10+;
- JaCoCo agent and CLI jars, supplied explicitly;
- Java for the bundled ChangeDistiller classifier.

Install:

```bash
python -m pip install -e .
```

Run the unit tests:

```bash
python -m unittest discover -s tests -v
```

Check the external toolchain:

```bash
defectcomplex doctor \
  --defects4j defects4j \
  --jacoco-agent /path/to/org.jacoco.agent-runtime.jar \
  --jacoco-cli /path/to/org.jacoco.cli-nodeps.jar
```

Screen one bug:

```bash
defectcomplex screen \
  --project Lang \
  --bug 10 \
  --workspace workspaces/Lang-10 \
  --output results/Lang-10.json \
  --jacoco-agent /path/to/org.jacoco.agent-runtime.jar \
  --jacoco-cli /path/to/org.jacoco.cli-nodeps.jar
```

The command fails closed: unsupported VCS layouts, untraceable test provenance,
missing JaCoCo evidence, coupled method repairs, compilation failures, and
infrastructure errors are recorded as invalid gates rather than counted as
successful samples.

## A/B/C mapping

For every admitted method sample:

| Arm | Production code visible to Agent | Fault hint | Visible tests |
|---|---|---:|---|
| A | `V_ref` (fixed) | No | genuine pre-fix tests |
| B | `V_fault(m)` | No | same genuine pre-fix tests |
| C | `V_fault(m)` | Yes | same genuine pre-fix tests |

All generated tests are evaluated on both `V_ref` and `V_fault(m)`.  This
preserves the earlier A/B/C experiment rather than silently redefining A as a
second faulty-version prompt arm.

