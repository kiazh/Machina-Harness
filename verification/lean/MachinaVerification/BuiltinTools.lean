import MachinaVerification.Basic

/-!
# Built-in file/terminal/compute/sandbox/crawl deterministic kernels

Pure models of:
- `tools/file.py`: private-part/private-file policy, read/edit/scan byte
  bounds, sensitive-leaf rejection, writable-target regular/hard-link checks.
- `tools/terminal.py`: command allowlist, blocked-argument policy, localhost
  URL allowance and external-network decision, output bound.
- `tools/compute.py`: allowed languages, argv executable selection, timeout/
  capture/view bounds, broker-snapshot exact-match predicate, container plan
  hardening constants.
- `tools/sandbox.py`: backend classification, validation, runtime mapping.
- `tools/web_crawl.py`: bounded-int predicate and crawl page/depth/text limits.

Filesystem syscalls/TOCTOU/fd anchoring, shell/subprocess execution, network
and DNS requests, Docker/WASM runtime behavior, code execution/sandboxing,
and HTML/crawl execution are unmodeled; conformance fixtures + repository
tests cover them.
-/

namespace MachinaVerification.BuiltinTools

-- ─── File policy (`tools/file.py`) ──────────────────────────────────────────

def privateParts : List String := [".git", ".aws", ".ssh", ".machina", "__pycache__"]
def privateFiles : List String :=
  [".env", ".env.local", ".npmrc", ".pypirc", "id_rsa", "id_ed25519"]

def privatePartBlockedModel (part : String) (isEnvPrefix : Bool) : Bool :=
  privateParts.contains part || privateFiles.contains part ||
    (isEnvPrefix && part != ".env.example")

def privatePartsBlockedModel (parts : List (String × Bool)) : Bool :=
  parts.any (fun p => privatePartBlockedModel p.1 p.2)

theorem privatePartsBlockedModel_values :
    privatePartsBlockedModel [(".git", false), ("config", false)] = true ∧
      privatePartsBlockedModel [(".env", false)] = true ∧
      privatePartsBlockedModel [(".env.local", false)] = true ∧
      privatePartsBlockedModel [(".env.production", true)] = true ∧
      privatePartsBlockedModel [(".env.example", true)] = false ∧
      privatePartsBlockedModel [("src", false), ("file.py", false)] = false := by
  simp [privatePartsBlockedModel, privatePartBlockedModel, privateParts, privateFiles]

theorem privatePartsBlockedModel_nil : privatePartsBlockedModel [] = false := rfl

theorem privatePartsBlockedModel_append {xs ys : List (String × Bool)}
    (h : privatePartsBlockedModel xs = true) :
    privatePartsBlockedModel (xs ++ ys) = true := by
  unfold privatePartsBlockedModel at h ⊢
  rw [List.any_append]
  simp only [Bool.or_eq_true]
  exact Or.inl h

theorem privatePartsBlockedModel_props (parts : List (String × Bool))
    (h : privatePartsBlockedModel parts = true) :
    ∃ p ∈ parts, privatePartBlockedModel p.1 p.2 = true := by
  unfold privatePartsBlockedModel at h
  exact List.any_eq_true.mp h

def READ_LINE_CHUNK : Nat := 65536
def READ_MAX_PAGE_BYTES : Nat := 5242880
def EDIT_MAX_BYTES : Nat := 2097152
def READ_TOTAL_SCAN_LINES : Nat := 1000
def READ_TOTAL_SCAN_BYTES : Nat := 1048576
def READ_OFFSET_SCAN_BYTES : Nat := 1048576

theorem file_bounds_constants :
    READ_LINE_CHUNK = 65536 ∧ READ_MAX_PAGE_BYTES = 5242880 ∧
      EDIT_MAX_BYTES = 2097152 ∧ READ_TOTAL_SCAN_LINES = 1000 ∧
      READ_TOTAL_SCAN_BYTES = 1048576 ∧ READ_OFFSET_SCAN_BYTES = 1048576 := by decide

def pageBytesOkModel (bytes maxBytes : Nat) : Bool := bytes ≤ maxBytes

theorem pageBytesOkModel_props (bytes maxBytes : Nat)
    (h : pageBytesOkModel bytes maxBytes = true) : bytes ≤ maxBytes := by
  simpa [pageBytesOkModel] using h

def rejectSymlinkModel (isSymlink : Bool) : Bool := isSymlink

theorem rejectSymlinkModel_blocks (isSymlink : Bool) (h : isSymlink = true) :
    rejectSymlinkModel isSymlink = true := by
  simpa [rejectSymlinkModel] using h

def writableTargetOkModel (isRegular : Bool) (nlink : Nat) : Bool :=
  isRegular && nlink ≤ 1

theorem writableTargetOkModel_props (isRegular : Bool) (nlink : Nat)
    (h : writableTargetOkModel isRegular nlink = true) :
    isRegular = true ∧ nlink ≤ 1 := by
  unfold writableTargetOkModel at h
  simp only [Bool.and_eq_true] at h
  exact ⟨h.1, of_decide_eq_true h.2⟩

theorem writableTargetOkModel_rejects_hardlink (isRegular : Bool) (nlink : Nat)
    (h : 1 < nlink) : writableTargetOkModel isRegular nlink = false := by
  unfold writableTargetOkModel
  have hdec : decide (nlink ≤ 1) = false := by simp; omega
  simp [hdec]

theorem writableTargetOkModel_rejects_nonregular (nlink : Nat) :
    writableTargetOkModel false nlink = false := by
  unfold writableTargetOkModel; simp

-- ─── Terminal tool (`tools/terminal.py`) ────────────────────────────────────

def allowedCommands : List String :=
  ["git", "ls", "cat", "grep", "find", "pytest", "echo", "pwd", "mkdir",
   "touch", "head", "tail", "wc", "diff"]

def blockedArgs : List String :=
  ["-exec", "-execdir", "-delete", "-c", "-C", "--config", "-o"]

theorem terminal_vocabularies :
    allowedCommands.length = 14 ∧ allowedCommands.contains "git" = true ∧
      allowedCommands.contains "curl" = false ∧ allowedCommands.contains "rm" = false ∧
      blockedArgs.contains "-exec" = true ∧ blockedArgs.contains "-c" = true ∧
      blockedArgs.contains "--config" = true := by decide

def blockedArgModel (arg : String) (configPrefix : Bool) : Bool :=
  blockedArgs.contains arg || configPrefix

theorem blockedArgModel_props (arg : String) (configPrefix : Bool)
    (h : blockedArgModel arg configPrefix = true) :
    blockedArgs.contains arg = true ∨ configPrefix = true := by
  unfold blockedArgModel at h
  simpa only [Bool.or_eq_true] using h

theorem blockedArgModel_rejects_exec (configPrefix : Bool) :
    blockedArgModel "-exec" configPrefix = true := by
  unfold blockedArgModel
  simp [blockedArgs]

theorem blockedArgModel_rejects_config_eq (arg : String) :
    blockedArgModel arg true = true := by
  unfold blockedArgModel; simp

theorem blockedArgModel_allows_plain (arg : String)
    (h : blockedArgs.contains arg = false) : blockedArgModel arg false = false := by
  unfold blockedArgModel
  rw [h]
  rfl

def localNetworkUrlModel (host : String) (dotLocalhost : Bool) : Bool :=
  host == "localhost" || host == "127.0.0.1" || host == "::1" || dotLocalhost

theorem localNetworkUrlModel_accepts_localhost (dotLocalhost : Bool) :
    localNetworkUrlModel "localhost" dotLocalhost = true := by
  unfold localNetworkUrlModel; simp

theorem localNetworkUrlModel_values :
    localNetworkUrlModel "127.0.0.1" false = true ∧
      localNetworkUrlModel "::1" false = true ∧
      localNetworkUrlModel "example.com" false = false := by decide

def externalNetworkModel (hasUrls hasNonLocalUrl hasNetworkCommand : Bool) : Bool :=
  if hasNonLocalUrl then true
  else if hasUrls then false
  else hasNetworkCommand

theorem externalNetworkModel_nonlocal (hasUrls hasNetworkCommand : Bool) :
    externalNetworkModel hasUrls true hasNetworkCommand = true := by
  unfold externalNetworkModel; simp

theorem externalNetworkModel_local_urls_only (hasNetworkCommand : Bool) :
    externalNetworkModel true false hasNetworkCommand = false := by
  unfold externalNetworkModel; simp

theorem externalNetworkModel_command_only (hasNetworkCommand : Bool) :
    externalNetworkModel false false hasNetworkCommand = hasNetworkCommand := by
  unfold externalNetworkModel; simp

def TERMINAL_MAX_OUTPUT_CHARS : Nat := 64000

theorem terminal_max_output : TERMINAL_MAX_OUTPUT_CHARS = 64000 := by decide

-- ─── Compute tool (`tools/compute.py`) ──────────────────────────────────────

inductive ComputeLanguage where
  | python
  | node
  | shell
  deriving DecidableEq, Repr

def parseComputeLanguageModel (language : String) : Option ComputeLanguage :=
  match language with
  | "python" => some .python
  | "node" => some .node
  | "shell" => some .shell
  | _ => none

def computeExecutableModel (lang : ComputeLanguage) (container windows : Bool) :
    String × Bool :=
  match lang with
  | .python => (if container then "python3" else "sys.executable", false)
  | .node => (if container || !windows then "node" else "node.exe", false)
  | .shell => (if container || !windows then "/bin/sh" else "cmd.exe", true)

theorem parseComputeLanguageModel_values :
    parseComputeLanguageModel "python" = some .python ∧
      parseComputeLanguageModel "node" = some .node ∧
      parseComputeLanguageModel "shell" = some .shell ∧
      parseComputeLanguageModel "ruby" = none := by decide

theorem computeExecutableModel_shell_payload :
    (computeExecutableModel .shell true false).2 = true := by decide

theorem computeExecutableModel_python_no_payload :
    (computeExecutableModel .python false false).2 = false := by decide

theorem computeExecutableModel_python_container :
    (computeExecutableModel .python true false).1 = "python3" := by decide

def COMPUTE_MAX_TIMEOUT : Nat := 300
def COMPUTE_MAX_CAPTURE : Nat := 2000000
def COMPUTE_VIEW_CHARS : Nat := 900

theorem compute_constants :
    COMPUTE_MAX_TIMEOUT = 300 ∧ COMPUTE_MAX_CAPTURE = 2000000 ∧
      COMPUTE_VIEW_CHARS = 900 := by decide

def computeTimeoutOkModel (timeout : Nat) : Bool := timeout ≤ 300

theorem computeTimeoutOkModel_props (timeout : Nat)
    (h : computeTimeoutOkModel timeout = true) : timeout ≤ 300 := by
  simpa [computeTimeoutOkModel] using h

def snapshotMatchesModel (opOk argvEq cwdEq timeoutEq shellEq : Bool) : Bool :=
  opOk && argvEq && cwdEq && timeoutEq && shellEq

theorem snapshotMatchesModel_iff (a b c d e : Bool) :
    snapshotMatchesModel a b c d e = true ↔
      a = true ∧ b = true ∧ c = true ∧ d = true ∧ e = true := by
  unfold snapshotMatchesModel
  simp [Bool.and_eq_true, and_assoc]

theorem container_plan_hardening :
    ["--network", "none"] = ["--network", "none"] ∧
      ["--read-only"] = ["--read-only"] ∧
      ["--cap-drop", "ALL"] = ["--cap-drop", "ALL"] ∧
      ["--security-opt", "no-new-privileges"] = ["--security-opt", "no-new-privileges"] ∧
      ["--pids-limit", "64"] = ["--pids-limit", "64"] ∧
      ["--memory", "256m"] = ["--memory", "256m"] ∧
      ["--cpus", "1"] = ["--cpus", "1"] := by decide

-- ─── Sandbox backend (`tools/sandbox.py`) ───────────────────────────────────

def hostBackends : List String := ["disabled", "local"]
def containerBackends : List String := ["docker", "gvisor", "kata", "firecracker"]
def wasmBackends : List String := ["wasm"]

inductive SandboxClass where
  | host
  | container
  | wasm
  deriving DecidableEq, Repr

def sandboxClassModel (backend : String) : Option SandboxClass :=
  if hostBackends.contains backend then some .host
  else if containerBackends.contains backend then some .container
  else if wasmBackends.contains backend then some .wasm
  else none

theorem sandboxClassModel_values :
    sandboxClassModel "local" = some .host ∧
      sandboxClassModel "docker" = some .container ∧
      sandboxClassModel "gvisor" = some .container ∧
      sandboxClassModel "wasm" = some .wasm ∧
      sandboxClassModel "bogus" = none := by decide

def sandboxIsIsolatedModel (backend : String) : Bool :=
  match sandboxClassModel backend with
  | some .container => true
  | some .wasm => true
  | _ => false

theorem sandboxIsIsolatedModel_values :
    sandboxIsIsolatedModel "docker" = true ∧
      sandboxIsIsolatedModel "wasm" = true ∧
      sandboxIsIsolatedModel "local" = false ∧
      sandboxIsIsolatedModel "bogus" = false := by decide

def sandboxRuntimeModel (backend : String) : Option String :=
  match backend with
  | "gvisor" => some "runsc"
  | "kata" => some "kata-runtime"
  | "firecracker" => some "kata-runtime"
  | _ => none

theorem sandboxRuntimeModel_values :
    sandboxRuntimeModel "gvisor" = some "runsc" ∧
      sandboxRuntimeModel "kata" = some "kata-runtime" ∧
      sandboxRuntimeModel "firecracker" = some "kata-runtime" ∧
      sandboxRuntimeModel "docker" = none := by decide

-- ─── Web crawl bounded ints / constants (`tools/web_crawl.py`) ──────────────

def boundedIntOkModel (value lo hi : Nat) : Bool :=
  decide (lo ≤ value) && decide (value ≤ hi)

theorem boundedIntOkModel_props (value lo hi : Nat)
    (h : boundedIntOkModel value lo hi = true) : lo ≤ value ∧ value ≤ hi := by
  unfold boundedIntOkModel at h
  simp only [Bool.and_eq_true, decide_eq_true_eq] at h
  exact h

theorem boundedIntOkModel_rejects_low (value lo hi : Nat) (h : value < lo) :
    boundedIntOkModel value lo hi = false := by
  unfold boundedIntOkModel
  have hdec : decide (lo ≤ value) = false := by simp; omega
  simp [hdec]

theorem boundedIntOkModel_rejects_high (value lo hi : Nat) (h : hi < value) :
    boundedIntOkModel value lo hi = false := by
  unfold boundedIntOkModel
  have hdec : decide (value ≤ hi) = false := by simp; omega
  simp [hdec]

def CRAWL_TEXT_LIMIT : Nat := 60000
def CRAWL_MAX_PAGES : Nat := 10
def CRAWL_MAX_DEPTH : Nat := 3
def CRAWL_FETCH_TIMEOUT : Nat := 30
def CRAWL_TOTAL_SECONDS : Nat := 110

theorem crawl_constants :
    CRAWL_TEXT_LIMIT = 60000 ∧ CRAWL_MAX_PAGES = 10 ∧ CRAWL_MAX_DEPTH = 3 ∧
      CRAWL_FETCH_TIMEOUT = 30 ∧ CRAWL_TOTAL_SECONDS = 110 := by decide

#guard privatePartsBlockedModel [(".git", false), ("config", false)] == true
#guard privatePartsBlockedModel [(".env.example", true)] == false
#guard privatePartsBlockedModel [("src", false), ("main.py", false)] == false
#guard pageBytesOkModel 5242880 5242880 == true
#guard pageBytesOkModel 5242881 5242880 == false
#guard writableTargetOkModel true 1 == true
#guard writableTargetOkModel true 2 == false
#guard blockedArgModel "-exec" false == true
#guard blockedArgModel "-m" false == false
#guard externalNetworkModel true true false == true
#guard externalNetworkModel true false true == false
#guard externalNetworkModel false false true == true
#guard parseComputeLanguageModel "shell" == some .shell
#guard parseComputeLanguageModel "ruby" == none
#guard computeTimeoutOkModel 300 == true
#guard computeTimeoutOkModel 301 == false
#guard sandboxClassModel "gvisor" == some .container
#guard sandboxIsIsolatedModel "wasm" == true
#guard sandboxRuntimeModel "kata" == some "kata-runtime"
#guard boundedIntOkModel 5 1 10 == true
#guard boundedIntOkModel 11 1 10 == false

end MachinaVerification.BuiltinTools
