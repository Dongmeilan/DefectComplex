# DefectComplex gate protocol

## 1. Version and test provenance

- `V_ref`: Defects4J fixed production revision.
- `V_bug`: Defects4J buggy production revision, used to extract buggy method
  implementations and verify the original real fault.
- `T_old`: tests obtained from the project's real pre-fix VCS revision.
- `T_new`: tests added or modified by the fix.
- `T_trigger`: Defects4J metadata listing tests that expose the bug.

`T_trigger` is not automatically hidden.  A trigger is visible if and only if
the same test method existed unchanged in the real pre-fix revision.  If such a
visible old test already fails on the isolated fault, the sample is rejected
from the Agent-added-detection experiment.

## 2. Method extraction and effective lines

For each production class changed between buggy and fixed revisions, methods
are paired by class, name, parameter types, and constructor status.  A fallback
pairing by class/name/arity is used only to identify signature changes.

For target method `m`:

```text
L_lex(m) = fixed-side changed lines excluding blank, comment-only,
           and structure-only lines
L_eff(m) = L_lex(m) ∩ L_JaCoCo_instruction(m)
```

`|L_eff(m)| >= 4` is required.  No non-instruction line enters either the size
gate or the coverage denominator.

## 3. Visible-old-test coverage gate

The fixed production code is combined with `T_old`.  Fixed-only test files are
removed and modified tests are restored to their pre-fix contents.  Tests must
compile and pass before coverage is accepted.

```text
MCC_old(m) = |L_eff(m) ∩ L_covered(T_old)| / |L_eff(m)|
```

The method passes the coverage-gap gate iff `MCC_old(m) < 0.60`.

## 4. Change category and substantive behavior

ChangeDistiller fine-grained operations are mapped to:

- `FUNCTION_ADD`;
- `SIGNATURE_CHANGE`;
- `BEHAVIORAL_LOCAL_CHANGE`;
- `DEPENDENCY_INVOCATION_CHANGE`.

AST normalization filters formatting-only, trivial type/keyword, local
extraction, and local-variable rename changes.  Defects4J's minimized repair
and reproducible trigger provide bug-level evidence; method-level evidence is
established by isolation.

## 5. Method-level isolation

For each paired target method with a buggy implementation:

```text
V_fault(m) = V_ref with only fixed method m replaced by its buggy body/signature
```

Required gates:

1. `V_ref + T_old` compiles and passes;
2. `V_fault(m) + T_old` compiles and passes;
3. `V_ref + evaluator tests` passes;
4. `V_fault(m) + evaluator tests` has a semantic failure attributable to the
   target bug;
5. the failure is not a build, dependency, JDK, classpath, timeout, or tooling
   failure.

Methods that cannot be isolated because of signature coupling, cross-method
dependencies, or multi-hunk atomicity are reported as `COUPLED_METHOD_CHANGE`
and excluded from the main method-level experiment.

## 6. Output and invalidity

Each result records every gate independently.  Infrastructure failures are
`INVALID`, not negative evidence about the Agent.  The final output includes
project/bug/method identity, old/fixed source, fixed-side lexical and effective
lines, coverage evidence, change categories, test provenance, isolation
evidence, and A/B/C workspace metadata.

