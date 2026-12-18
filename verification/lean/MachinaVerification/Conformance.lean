import MachinaVerification.Basic

/-!
# Conformance fixture parsing and process bridge

Parses the `key=value` output of `verification/conformance/export_fixtures.py`
and provides the IO helper the test executable uses to run the real Python
export through `IO.Process`. This is a conformance bridge, not a proof of
Python runtime behavior: it compares concrete exported values against the
checked-in golden file and against executable Lean model checks.
-/

namespace MachinaVerification.Conformance

def splitKVGo : List Char → List Char → Option (String × String)
  | _, [] => none
  | acc, '=' :: rest => some (String.ofList acc.reverse, String.ofList rest)
  | acc, c :: rest => splitKVGo (c :: acc) rest

def splitKV (line : String) : Option (String × String) :=
  splitKVGo [] line.toList

def parseFixtures (text : String) : List (String × String) :=
  (text.splitOn "\n").filterMap splitKV

def lookup (pairs : List (String × String)) (key : String) : Option String :=
  match pairs.find? (fun p => p.1 == key) with
  | some p => some p.2
  | none => none

def fixtureKeys (pairs : List (String × String)) : List String :=
  pairs.map Prod.fst

structure ExportRun where
  exitOk : Bool
  stdout : String
  stderr : String

/-- Run the real Python fixture exporter via IO.Process. Uses the repository
`.venv/bin/python` when present (unless overridden), keeping the test
deterministic across machines with the checked-in venv. -/
def runExporter (root : String) (pythonOverride : Option String) : IO ExportRun := do
  let py ← (match pythonOverride with
    | some p => pure p
    | none => do
        let venv := root ++ "/.venv/bin/python"
        let fileExists ← System.FilePath.pathExists venv
        pure (if fileExists then venv else "python3"))
  let script := root ++ "/verification/conformance/export_fixtures.py"
  let out ← IO.Process.output { cmd := py, args := #[script] }
  pure { exitOk := out.exitCode == 0, stdout := out.stdout, stderr := out.stderr }

end MachinaVerification.Conformance
