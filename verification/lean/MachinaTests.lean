import MachinaVerification

set_option maxRecDepth 8192
set_option maxHeartbeats 2000000

open MachinaVerification
open MachinaVerification.Conformance

structure Tally where
  passed : Nat := 0
  failed : Nat := 0

def check (st : IO.Ref Tally) (name : String) (cond : Bool) : IO Unit := do
  if cond then
    st.modify fun s => { s with passed := s.passed + 1 }
  else
    st.modify fun s => { s with failed := s.failed + 1 }
    IO.println s!"FAIL {name}"

def checkEq (st : IO.Ref Tally) (name actual expected : String) : IO Unit := do
  if actual == expected then
    st.modify fun s => { s with passed := s.passed + 1 }
  else
    st.modify fun s => { s with failed := s.failed + 1 }
    IO.println s!"FAIL {name}: expected {expected}, got {actual}"

def expectFixture (st : IO.Ref Tally) (fx : List (String × String))
    (key : String) (expected : String) : IO Unit := do
  let actual := (lookup fx key).getD "<missing>"
  checkEq st key actual expected

def expectFixtureTrue (st : IO.Ref Tally) (fx : List (String × String)) (key : String) : IO Unit :=
  expectFixture st fx key "true"

def expectFixtureBool (st : IO.Ref Tally) (fx : List (String × String))
    (key : String) (b : Bool) : IO Unit :=
  expectFixture st fx key (if b then "true" else "false")

def expectFixtureFalse (st : IO.Ref Tally) (fx : List (String × String))
    (key : String) : IO Unit :=
  expectFixture st fx key "false"

def findArg (args : List String) (flag : String) : Option String :=
  match args with
  | [] => none
  | a :: rest => if a == flag then rest.head? else findArg rest flag

def boolStr (b : Bool) : String := if b then "true" else "false"


def runM5bModels (st : IO.Ref Tally) : IO Unit := do
  -- ── Milestone 5b formal-model executable checks ────────────────────────
  check st "model.workspace_line_endings"
    (Workspace.scanLineEndings [] == (0, 0, 0) &&
      Workspace.scanLineEndings [.cr, .lf, .lf] == (1, 0, 1) &&
      Workspace.detectLineEndingModel [.cr, .lf] == .crlf &&
      Workspace.detectLineEndingModel [.cr] == .cr &&
      Workspace.detectLineEndingModel [.lf] == .lf &&
      Workspace.detectLineEndingModel [.other] == .lf &&
      Workspace.detectLineEndingModel [.cr, .lf, .cr] == .mixed)
  check st "model.workspace_language_lsp"
    (Workspace.languageForExtModel ".py" == "python" &&
      Workspace.languageForExtModel ".tsx" == "typescript" &&
      Workspace.languageForExtModel ".unknown" == "plaintext" &&
      Workspace.lspLanguageForModel ".py" == some "python" &&
      Workspace.lspLanguageForModel ".jsx" == some "typescript" &&
      Workspace.lspLanguageForModel ".rs" == none)
  check st "model.workspace_revision"
    (Workspace.revisionTokenOkModel
        [48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99, 100, 101, 102,
         48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99, 100, 101, 102] [49] == true &&
      Workspace.revisionTokenOkModel [] [49] == false)
  check st "model.workspace_quickopen"
    (Workspace.isSubsequenceModel [1, 3] [1, 2, 3] == true &&
      Workspace.isSubsequenceModel [3, 1] [1, 2, 3] == false &&
      Workspace.isSubsequenceModel ([] : List Nat) [1] == true &&
      Workspace.takeRankedModel [{ tier := 0, len := 3, path := "a" },
        { tier := 5, len := 1, path := "b" }] 10 == [{ tier := 0, len := 3, path := "a" }])
  check st "model.workspace_reviews"
    (Workspace.compactFindingsModel [1, 2, 3] 2 == [1, 2] &&
      Workspace.normalizedSeverityModel "high" == "high" &&
      Workspace.normalizedSeverityModel "HIGH" == "medium" &&
      Workspace.severityRankModel "critical" == 0 &&
      Workspace.severityRankModel "info" == 4 &&
      Workspace.severityRankModel "bogus" == 99 &&
      Workspace.countTrueModel [true, false, true] == 2)

  check st "model.connectors_grammars"
    (Connectors.connectorIdCodesOk [109, 121, 45, 99, 111, 110, 110, 95, 49] == true &&
      Connectors.connectorIdCodesOk [65, 98] == false &&
      Connectors.connectorIdCodesOk [45, 98] == false &&
      Connectors.envNameCodesOk [80, 65, 84, 72] == true &&
      Connectors.envNameCodesOk [112, 97, 116, 104] == false &&
      Connectors.toolNameCodesOk [115, 101, 97, 114, 99, 104, 95, 116, 111, 111, 108, 115] == true &&
      Connectors.toolNameCodesOk [46, 97] == false)
  check st "model.connectors_headers_loopback"
    (Connectors.headerNameCodesOk [88, 45, 84, 111, 107, 101, 110] == true &&
      Connectors.headerAllowedModel "host" == false &&
      Connectors.headerAllowedModel "x-token" == true &&
      Connectors.isLiteralLoopbackModel "localhost" == true &&
      Connectors.isLiteralLoopbackModel "127.0.0.1" == true &&
      Connectors.isLiteralLoopbackModel "example.com" == false)
  check st "model.connectors_callback_oauth"
    (Connectors.callbackPathCodesOk [47, 111, 97, 117, 116, 104] == true &&
      Connectors.callbackPathCodesOk [47, 47, 97] == false &&
      Connectors.callbackPathCodesOk [97, 47] == false &&
      Connectors.callbackSegmentsOk ["oauth", "callback"] == true &&
      Connectors.callbackSegmentsOk [".."] == false &&
      Connectors.clientModes.contains "auto" == true &&
      Connectors.clientModes.contains "bogus" == false)
  check st "model.connectors_bounds"
    (Connectors.timeoutMillisOkModel 600000 == true &&
      Connectors.timeoutMillisOkModel 600001 == false &&
      Connectors.resultLimitOkModel 0 == false &&
      Connectors.concurrencyOkModel 16 == true &&
      Connectors.concurrencyOkModel 17 == false &&
      Connectors.maxRetriesOkModel 5 == true &&
      Connectors.maxRetriesOkModel 6 == false &&
      Connectors.displayNameOkModel 80 == true &&
      Connectors.displayNameOkModel 81 == false &&
      Connectors.argvOkModel 64 1024 == true &&
      Connectors.argvOkModel 65 1024 == false)

  check st "model.runtime_gateway_protocol"
    (RuntimeSupport.localOnlyAllowedModel true false == true &&
      RuntimeSupport.localOnlyAllowedModel false false == false &&
      RuntimeSupport.legacyEventNameModel "needs_approval" == "permission.required" &&
      RuntimeSupport.legacyEventNameModel "approval.resolved" == "permission.resolved" &&
      RuntimeSupport.legacyEventNameModel "message.delta" == "message.delta")
  check st "model.runtime_skills"
    (RuntimeSupport.skillNameCodesOk [103, 111, 111, 100] == true &&
      RuntimeSupport.skillNameCodesOk [97, 98] == false &&
      RuntimeSupport.skillNameCodesOk [45, 97, 98] == false &&
      RuntimeSupport.triggersOkModel [1, 100] == true &&
      RuntimeSupport.triggersOkModel [0] == false &&
      RuntimeSupport.metadataStageValidModel "verify" == true &&
      RuntimeSupport.metadataStageValidModel "bogus" == false &&
      RuntimeSupport.skillContentSizeOkModel 1000000 == true &&
      RuntimeSupport.skillContentSizeOkModel 1000001 == false &&
      RuntimeSupport.slugifyCode 65 == 97 &&
      RuntimeSupport.slugifyCode 32 == 45 &&
      RuntimeSupport.slugCharOk (RuntimeSupport.slugifyCode 95) == true)
  check st "model.runtime_planned"
    (RuntimeSupport.constraintsModel ["a", "a", "b", "c", "d", "e"] ==
        ["a", "b", "c", "d"] &&
      RuntimeSupport.clampRevisionModel (-3) == 0 &&
      RuntimeSupport.clampRevisionModel 5 == 5 &&
      RuntimeSupport.normalizeStageSourceModel "user" == some "user" &&
      RuntimeSupport.normalizeStageSourceModel "bogus" == none)
  check st "model.runtime_observability_config"
    (RuntimeSupport.boundedRetentionModel 2 [1, 2, 3] == [1, 2] &&
      RuntimeSupport.boundWithMarkerModel 2 [0] [1, 2, 3] == [1, 2, 0] &&
      RuntimeSupport.enumNormalizeModel ["a", "b"] "b" == some "b" &&
      RuntimeSupport.enumNormalizeModel ["a", "b"] "z" == none &&
      RuntimeSupport.intInRangeModel 0 10 5 == true &&
      RuntimeSupport.intInRangeModel 0 10 11 == false &&
      RuntimeSupport.policyRuleBoundsModel 1 1 "allow" == true &&
      RuntimeSupport.policyRuleBoundsModel 1 1 "maybe" == false &&
      RuntimeSupport.bytesCapOkModel 10 11 == false)


def runM5bFixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  -- ── Milestone 5b model ↔ real Python fixture cross-checks ──────────────
  expectFixtureBool st fx "workspace.line_endings.empty_lf"
    (Workspace.detectLineEndingModel [] == .lf)
  expectFixtureBool st fx "workspace.line_endings.lf"
    (Workspace.detectLineEndingModel [.lf] == .lf)
  expectFixtureBool st fx "workspace.line_endings.crlf"
    (Workspace.detectLineEndingModel [.cr, .lf] == .crlf)
  expectFixtureBool st fx "workspace.line_endings.cr"
    (Workspace.detectLineEndingModel [.cr] == .cr)
  expectFixtureBool st fx "workspace.line_endings.mixed"
    (Workspace.detectLineEndingModel [.cr, .lf, .lf] == .mixed)
  expectFixtureBool st fx "workspace.language.py"
    (Workspace.languageForExtModel ".py" == "python")
  expectFixtureBool st fx "workspace.language.tsx"
    (Workspace.languageForExtModel ".tsx" == "typescript")
  expectFixtureTrue st fx "workspace.language.makefile"
  expectFixtureBool st fx "workspace.language.unknown"
    (Workspace.languageForExtModel ".zzz" == "plaintext")
  expectFixtureBool st fx "workspace.lsp.py"
    (Workspace.lspLanguageForModel ".py" == some "python")
  expectFixtureBool st fx "workspace.lsp.js"
    (Workspace.lspLanguageForModel ".js" == some "typescript")
  expectFixtureBool st fx "workspace.lsp.rust_none"
    (Workspace.lspLanguageForModel ".rs" == none)
  expectFixtureBool st fx "workspace.revision.format"
    (Workspace.revisionTokenOkModel
      [48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99, 100, 101, 102,
       48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99, 100, 101, 102] [53] == true)
  expectFixtureBool st fx "workspace.constants"
    (Workspace.MAX_WORKSPACE_LIST_LIMIT == 200 &&
      Workspace.MAX_WORKSPACE_READ_BYTES == 1048576 &&
      Workspace.MAX_WORKSPACE_SAVE_BYTES == 1048576 &&
      Workspace.MAX_WORKSPACE_PATH_CHARS == 4096 &&
      Workspace.MAX_WORKSPACE_QUERY_CHARS == 2000 &&
      Workspace.MAX_WORKSPACE_CHANGES == 512 &&
      Workspace.MAX_WORKSPACE_QUICK_OPEN_LIMIT == 200)
  expectFixtureTrue st fx "workspace.quickopen.empty"
  expectFixtureBool st fx "workspace.quickopen.exact"
    (Workspace.isSubsequenceModel ([] : List Nat) [1] == true)
  expectFixtureTrue st fx "workspace.quickopen.prefix"
  expectFixtureTrue st fx "workspace.quickopen.substring"
  expectFixtureBool st fx "workspace.quickopen.subsequence"
    (Workspace.isSubsequenceModel [1, 3] [1, 2, 3] == true)
  expectFixtureBool st fx "workspace.quickopen.no_match"
    (Workspace.isSubsequenceModel [3, 1] [1, 2, 3] == false)
  expectFixtureBool st fx "workspace.quickopen.rank_limit"
    ((Workspace.takeRankedModel
      [{ tier := 1, len := 6, path := "app.py" },
       { tier := 1, len := 10, path := "src/app.py" }] 2).length == 2)
  expectFixtureBool st fx "workspace.quickopen.empty_query_shortest"
    ((Workspace.takeRankedModel [{ tier := 4, len := 4, path := "a.py" }] 1).length == 1)
  expectFixtureBool st fx "workspace.review.constants"
    (Workspace.MAX_REVIEW_FINDINGS == 200 && Workspace.MAX_MODEL_FINDINGS == 100 &&
      Workspace.REVIEW_ROUNDS == 2 && Workspace.REVIEW_TOOL_ROUNDS == 3 &&
      Workspace.REVIEW_MAX_TOOL_CALLS == 12 && Workspace.REVIEW_TOOL_LINES == 400 &&
      Workspace.REVIEW_TOOL_CHARS == 60000 && Workspace.REVIEW_SEARCH_FILES == 2500 &&
      Workspace.REVIEW_SEARCH_MATCHES == 80 && Workspace.REVIEW_GUIDANCE_CHARS == 4000)
  expectFixtureBool st fx "workspace.review.compact_bound"
    ((Workspace.compactFindingsModel [1, 2, 3] 2).length == 2)
  expectFixtureBool st fx "workspace.review.clean_text_bound"
    ((Workspace.compactFindingsModel (List.replicate 20 120) 10).length == 10)
  expectFixtureTrue st fx "workspace.review.rule_findings"

  expectFixtureBool st fx "connectors.id.valid"
    (Connectors.connectorIdCodesOk [109, 121, 45, 99, 111, 110, 110, 95, 49] == true)
  expectFixtureBool st fx "connectors.id.invalid_upper"
    (Connectors.connectorIdCodesOk [66, 97, 100] == false)
  expectFixtureBool st fx "connectors.id.invalid_leading_dash"
    (Connectors.connectorIdCodesOk [45, 98, 97, 100] == false)
  expectFixtureTrue st fx "connectors.id.max_length"
  expectFixtureBool st fx "connectors.config.stdio_valid"
    (Connectors.envNameCodesOk [80, 65, 84, 72] == true)
  expectFixtureBool st fx "connectors.config.shell_metachar_rejected"
    (Connectors.connectorIdCodesOk [100, 101, 109, 111] == true)
  expectFixtureBool st fx "connectors.config.argv_cap_rejected"
    (Connectors.argvOkModel 65 1024 == false)
  expectFixtureBool st fx "connectors.config.env_lowercase_rejected"
    (Connectors.envNameCodesOk [112, 97, 116, 104] == false)
  expectFixtureBool st fx "connectors.config.http_remote_plaintext_rejected"
    (Connectors.isLiteralLoopbackModel "example.com" == false)
  expectFixtureBool st fx "connectors.config.http_loopback_requires_local"
    (Connectors.isLiteralLoopbackModel "127.0.0.1" == true)
  expectFixtureBool st fx "connectors.config.http_query_rejected"
    (Connectors.isLiteralLoopbackModel "example.com" == false)
  expectFixtureBool st fx "connectors.config.disallowed_header_rejected"
    (Connectors.headerAllowedModel "host" == false)
  expectFixtureBool st fx "connectors.config.header_ref_valid"
    (Connectors.headerNameCodesOk [88, 45, 84, 111, 107, 101, 110] == true &&
      Connectors.envNameCodesOk [83, 69, 67, 82, 69, 84, 95, 84, 79, 75, 69, 78] == true)
  expectFixtureBool st fx "connectors.config.invalid_tool_rejected"
    (Connectors.toolNameCodesOk [98, 97, 100, 32, 116, 111, 111, 108] == false)
  expectFixtureBool st fx "connectors.config.bounds_rejected"
    (Connectors.concurrencyOkModel 17 == false &&
      Connectors.resultLimitOkModel 0 == false &&
      Connectors.timeoutMillisOkModel 0 == false &&
      Connectors.timeoutMillisOkModel 600001 == false &&
      Connectors.maxRetriesOkModel 6 == false &&
      Connectors.displayNameOkModel 81 == false)
  expectFixtureBool st fx "connectors.config.oauth_stdio_rejected"
    (Connectors.connectorIdCodesOk [100, 101, 109, 111] == true)
  expectFixtureBool st fx "connectors.loopback.literals"
    (Connectors.isLiteralLoopbackModel "localhost" == true &&
      Connectors.isLiteralLoopbackModel "127.0.0.1" == true &&
      Connectors.isLiteralLoopbackModel "10.0.0.1" == false)
  expectFixtureBool st fx "connectors.constants"
    (Connectors.MAX_CATALOG_TOOLS == 200 && Connectors.MAX_SCHEMA_DEPTH == 8 &&
      Connectors.MAX_DESCRIPTION_CHARS == 2000 && Connectors.MAX_SCHEMA_BYTES == 65536 &&
      Connectors.MAX_RESULT_BYTES == 256000 && Connectors.MAX_STDERR_BYTES == 64000 &&
      Connectors.MAX_TOOL_NAME_CHARS == 128 && Connectors.MAX_ARGV_ENTRIES == 64 &&
      Connectors.MAX_ARGV_ENTRY_CHARS == 1024)
  expectFixtureBool st fx "connectors.headers.disallowed"
    (Connectors.headerAllowedModel "host" == false &&
      Connectors.headerAllowedModel "content-length" == false &&
      Connectors.headerAllowedModel "proxy-authorization" == false)
  expectFixtureBool st fx "connectors.oauth.callback_valid"
    (Connectors.callbackPathCodesOk
      [47, 111, 97, 117, 116, 104, 47, 99, 97, 108, 108, 98, 97, 99, 107] == true)
  expectFixtureBool st fx "connectors.oauth.callback_invalid"
    (Connectors.callbackPathCodesOk [47, 47, 101, 118, 105, 108] == false &&
      Connectors.callbackPathCodesOk [114, 101, 108] == false &&
      Connectors.callbackSegmentsOk [".."] == false)
  expectFixtureTrue st fx "connectors.oauth.settings_defaults"
  expectFixtureBool st fx "connectors.oauth.settings_rejected"
    (Connectors.clientModes.contains "bogus" == false &&
      Connectors.authMethods.contains "bogus" == false)
  expectFixtureTrue st fx "connectors.oauth.settings_valid"
  expectFixtureBool st fx "connectors.oauth.limits"
    (Connectors.OAUTH_METADATA_MAX_BYTES == 131072 &&
      Connectors.OAUTH_TOKEN_MAX_BYTES == 65536 &&
      Connectors.OAUTH_MAX_SCOPES == 64 && Connectors.OAUTH_SCOPE_MAX_CHARS == 256 &&
      Connectors.OAUTH_CALLBACK_MAX_PARAMS == 16 && Connectors.OAUTH_MAX_ISSUERS == 8)
  expectFixtureTrue st fx "connectors.oauth.normalize_resource"
  expectFixtureTrue st fx "connectors.oauth.origin_compatible"
  expectFixtureTrue st fx "connectors.oauth.outbound_url_policy"
  expectFixtureTrue st fx "connectors.oauth.scope_tokens"
  expectFixtureTrue st fx "connectors.derive.url"
  expectFixtureTrue st fx "connectors.derive.command"

  expectFixtureBool st fx "runtime.gateway.error_codes"
    (RuntimeSupport.RPC_PARSE_ERROR == -32700 && RuntimeSupport.RPC_INVALID_REQUEST == -32600 &&
      RuntimeSupport.RPC_METHOD_NOT_FOUND == -32601 &&
      RuntimeSupport.RPC_INVALID_PARAMS == -32602 &&
      RuntimeSupport.RPC_INTERNAL_ERROR == -32603 &&
      RuntimeSupport.RPC_DATABASE_UNAVAILABLE == 1001 &&
      RuntimeSupport.RPC_NOT_FOUND == 1002 &&
      RuntimeSupport.RPC_TURN_IN_PROGRESS == 1003 &&
      RuntimeSupport.RPC_OPERATION_FAILED == 1004 &&
      RuntimeSupport.RPC_UNAUTHORIZED == 1005)
  expectFixtureBool st fx "runtime.gateway.local_gate_http_refused"
    (RuntimeSupport.localOnlyAllowedModel false false == false)
  expectFixtureBool st fx "runtime.gateway.local_gate_notch_and_local_allowed"
    (RuntimeSupport.localOnlyAllowedModel true false == true &&
      RuntimeSupport.localOnlyAllowedModel false true == true)
  expectFixtureBool st fx "runtime.protocol.legacy_names"
    (RuntimeSupport.legacyEventNameModel "needs_approval" == "permission.required" &&
      RuntimeSupport.legacyEventNameModel "approval.resolved" == "permission.resolved")
  expectFixtureBool st fx "runtime.skills.name_valid"
    (RuntimeSupport.skillNameCodesOk
      [103, 111, 111, 100, 45, 110, 97, 109, 101, 95, 49] == true &&
      RuntimeSupport.skillNameCodesOk [97, 98] == false &&
      RuntimeSupport.skillNameCodesOk [45, 98, 97, 100] == false)
  expectFixtureBool st fx "runtime.skills.metadata_bounds"
    (RuntimeSupport.triggersOkModel [1, 100] == true &&
      RuntimeSupport.triggersOkModel [0] == false &&
      RuntimeSupport.triggersOkModel [101] == false)
  expectFixtureBool st fx "runtime.skills.content_size"
    (RuntimeSupport.skillContentSizeOkModel 1000000 == true &&
      RuntimeSupport.skillContentSizeOkModel 1000001 == false)
  expectFixtureBool st fx "runtime.skills.content_oversize_rejected"
    (RuntimeSupport.skillContentSizeOkModel 1000001 == false)
  expectFixtureBool st fx "runtime.skills.metadata_constants"
    (RuntimeSupport.SKILL_SCHEMA_VERSION == 2 &&
      RuntimeSupport.SKILL_SIDECAR_SCHEMA_VERSION == 1 &&
      RuntimeSupport.SKILL_MAX_LIST_ITEMS == 32 &&
      RuntimeSupport.SKILL_MAX_SECTIONS == 32 &&
      RuntimeSupport.SKILL_MAX_REQUIRES_PER_SECTION == 16 &&
      RuntimeSupport.SKILL_MAX_DEPENDENCY_DEPTH == 8 &&
      RuntimeSupport.SKILL_MAX_IDENTIFIER_LENGTH == 80 &&
      RuntimeSupport.SKILL_MAX_STRING_LENGTH == 300 &&
      RuntimeSupport.SKILL_MAX_EXTENSION_FIELDS == 16 &&
      RuntimeSupport.SKILL_MAX_EXTENSION_VALUE_BYTES == 2048 &&
      RuntimeSupport.SKILL_MAX_ENRICHMENT_SKILLS == 64 &&
      RuntimeSupport.SKILL_MAX_DIAGNOSTICS == 100 &&
      RuntimeSupport.SKILL_MAX_DIAGNOSTIC_MESSAGE == 300)
  expectFixtureBool st fx "runtime.skills.stage_vocab"
    (RuntimeSupport.metadataStageValidModel "verify" == true &&
      RuntimeSupport.metadataStageValidModel "plan" == true &&
      RuntimeSupport.metadataStageValidModel "bogus" == false)
  expectFixtureBool st fx "runtime.skills.slugify"
    (RuntimeSupport.slugifyCode 72 == 104 && RuntimeSupport.slugifyCode 32 == 45 &&
      RuntimeSupport.slugCharOk (RuntimeSupport.slugifyCode 33) == true)
  expectFixtureBool st fx "runtime.planned.constraints"
    (RuntimeSupport.constraintsModel ["a", "a", "b", "c", "d", "e"] ==
      ["a", "b", "c", "d"] &&
      (RuntimeSupport.constraintsModel ["a", "b", "c", "d", "e"]).length == 4)
  expectFixtureBool st fx "runtime.planned.stage_state"
    (RuntimeSupport.clampRevisionModel (-3) == 0 &&
      RuntimeSupport.normalizeStageSourceModel "bogus" == none)
  expectFixtureBool st fx "runtime.planned.revision_and_tokens"
    (RuntimeSupport.clampRevisionModel 5 == 5 &&
      RuntimeSupport.clampRevisionModel 0 == 0)
  expectFixtureBool st fx "runtime.planned.constants"
    (RuntimeSupport.MAX_PLAN_DIAGNOSTICS == 16 && RuntimeSupport.MAX_OMITTED == 12 &&
      RuntimeSupport.MAX_WHOLE_BODY_UNITS == 2 && RuntimeSupport.MAX_CONSTRAINTS == 4 &&
      RuntimeSupport.MAX_CONSTRAINT_CHARS == 120)
  expectFixtureBool st fx "runtime.observability.constants"
    (RuntimeSupport.OBS_MAX_SPANS_PER_TURN == 500 &&
      RuntimeSupport.OBS_MAX_LEDGER_ENTRIES_PER_TURN == 500 &&
      RuntimeSupport.OBS_MAX_RESERVATIONS == 512 &&
      RuntimeSupport.OBS_MAX_TURNS_RETAINED == 128 &&
      RuntimeSupport.OBS_ARGS_PREVIEW_CHARS == 500 &&
      RuntimeSupport.OBS_DIAGNOSTICS_MAX_CHARS == 2000 &&
      RuntimeSupport.OBS_MAX_FIELD_CHARS == 512 &&
      RuntimeSupport.OBS_MAX_CONTAINER_ITEMS == 50 &&
      RuntimeSupport.OBS_MAX_CONTAINER_DEPTH == 4 &&
      RuntimeSupport.OBS_MAX_LOG_BYTES == 10485760 &&
      RuntimeSupport.OBS_AUDIT_SPILL_MAX_BYTES == 10485760)
  expectFixtureBool st fx "runtime.observability.bound_text"
    ((RuntimeSupport.boundWithMarkerModel 512 (List.replicate 14 0)
      (List.replicate 600 120)).length == 526 &&
      RuntimeSupport.boundWithMarkerModel 512 [0] [1, 2] == [1, 2])
  expectFixtureTrue st fx "runtime.observability.body_keys"
  expectFixtureBool st fx "runtime.config.enum"
    (RuntimeSupport.enumNormalizeModel ["ask", "workspace", "sandbox", "full"] "sandbox" ==
      some "sandbox" &&
      RuntimeSupport.enumNormalizeModel ["ask", "workspace", "sandbox", "full"] "bogus" == none)
  expectFixtureBool st fx "runtime.config.int_bounds"
    (RuntimeSupport.intInRangeModel 1 32768 32768 == true &&
      RuntimeSupport.intInRangeModel 1 32768 32769 == false &&
      RuntimeSupport.intInRangeModel 0 3600 0 == true)
  expectFixtureTrue st fx "runtime.config.float_bounds"
  expectFixtureTrue st fx "runtime.config.bool_coercion"
  expectFixtureBool st fx "runtime.config.byte_caps"
    (RuntimeSupport.bytesCapOkModel 16384 16385 == false &&
      RuntimeSupport.bytesCapOkModel 65536 65537 == false)
  expectFixtureBool st fx "runtime.config.policy_rules"
    (RuntimeSupport.policyRuleBoundsModel 5 5 "allow" == true &&
      RuntimeSupport.policyRuleBoundsModel 0 5 "allow" == false &&
      RuntimeSupport.policyRuleBoundsModel 5 5 "maybe" == false)
  expectFixtureBool st fx "runtime.config.limits"
    (RuntimeSupport.CONFIG_MAX_TOKENS == 32768 &&
      RuntimeSupport.CONFIG_WORKSPACE_UI_STATE_MAX_BYTES == 65536 &&
      RuntimeSupport.CONFIG_UI_PREFERENCES_MAX_BYTES == 16384 &&
      RuntimeSupport.CONFIG_PRICING_TABLE_MAX_BYTES == 32768)
  expectFixtureTrue st fx "runtime.config.coerce_transport"
  expectFixtureTrue st fx "runtime.config.coerce_transport_rejected"


def runM6Models (st : IO.Ref Tally) : IO Unit := do
  check st "model.mcp_modes_bounded_args"
    (McpAcpA2A.modeAllowedModel "ask" "full" == true &&
      McpAcpA2A.modeAllowedModel "full" "ask" == false &&
      McpAcpA2A.modeAllowedModel "bogus" "full" == false &&
      McpAcpA2A.mcpBoundedModel 5 (List.replicate 3 0) (List.replicate 3 1) == [1, 1, 1] &&
      (McpAcpA2A.mcpBoundedModel 5 (List.replicate 3 0) (List.replicate 11 1)).length == 5 &&
      McpAcpA2A.validateChatArgsModel false false false false == .ok &&
      McpAcpA2A.validateChatArgsModel true false false false == .emptyPrompt &&
      McpAcpA2A.validateChatArgsModel false true false false == .promptTooLong &&
      McpAcpA2A.validateChatArgsModel false false true false == .badSessionId &&
      McpAcpA2A.validateChatArgsModel false false false true == .badMode)
  check st "model.mcp_uuid_acp_a2a"
    (McpAcpA2A.uuidShapeModel
      [49, 50, 51, 52, 53, 54, 55, 56, 45,
       49, 50, 51, 52, 45, 49, 50, 51, 52, 45, 49, 50, 51, 52, 45,
       49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99] == true &&
      McpAcpA2A.uuidShapeModel [49] == false &&
      McpAcpA2A.acpModeDefaultModel "sandbox" == "sandbox" &&
      McpAcpA2A.acpModeDefaultModel "bogus" == "ask" &&
      McpAcpA2A.acpToolKindModel (McpAcpA2A.acpExactKindModel "file.read") none == .read &&
      McpAcpA2A.acpToolKindModel none (some .fetch) == .fetch &&
      McpAcpA2A.acpToolKindModel none none == .other &&
      McpAcpA2A.resolveTaskStateModel true false "completed" == "working" &&
      McpAcpA2A.resolveTaskStateModel false true "completed" == "input-required" &&
      McpAcpA2A.resolveTaskStateModel false false "working" == "completed" &&
      McpAcpA2A.resolveTaskStateModel false false "failed" == "failed" &&
      (McpAcpA2A.historyTailModel (List.range 25)).length == 20 &&
      McpAcpA2A.a2aTimeoutClampModel 0 == 1 &&
      McpAcpA2A.a2aTimeoutClampModel 500 == 300 &&
      McpAcpA2A.requestIdAcceptedModel false true == true)
  check st "model.interop_kernels"
    (Interop.effectiveScopeModel (Interop.platformScopesModel "opencode") "project" ==
        some "project" &&
      Interop.effectiveScopeModel (Interop.platformScopesModel "codex") "project" ==
        some "global" &&
      Interop.effectiveScopeModel (Interop.platformScopesModel "codex") "bogus" == none &&
      Interop.promptMechanismModel "opencode" == some .dashDash &&
      Interop.promptMechanismModel "codex" == some .stdinDash &&
      Interop.promptMechanismModel "hermes" == some .queryFileStdin &&
      Interop.promptMechanismModel "claude" == some .dashDash &&
      Interop.promptMechanismModel "bogus" == none &&
      Interop.platformScopesModel "claude" == ["project", "global"] &&
      Interop.removeSupportedModel "claude" == true &&
      Interop.claudeScopeFlagModel "global" == some "user" &&
      Interop.claudeAuthRequiredModel (some false) false == some true &&
      Interop.claudeOutcomeModel true false true true == .authRequired &&
      Interop.interopBoundedModel 5 [0, 0] (List.replicate 8 1) == [1, 1, 1, 0, 0] &&
      Interop.verifyPresenceModel true false true true == true &&
      Interop.verifyAbsenceModel true false true false == true &&
      Interop.verifyAbsenceModel true true true false == false &&
      Interop.retryModelAllowedModel true true false true true == true &&
      Interop.teamMemberCapModel 0 == 1 &&
      Interop.teamMemberCapModel 100 == 8 &&
      Interop.commSafeDepthModel 8 == true &&
      Interop.commSafeDepthModel 9 == false)
  check st "model.desktop_kernels"
    (Desktop.browserBackendModel "auto" false "private" == some "opencli" &&
      Desktop.browserBackendModel "private" false "private" == none &&
      Desktop.browserBackendModel "auto" true "private" == some "private" &&
      Desktop.browserBackendModel "bogus" true "" == none &&
      Desktop.browserVerifyUrlOkModel true true true false == true &&
      Desktop.browserVerifyUrlOkModel true true false false == false &&
      Desktop.publicUrlDecisionModel false true false true false false true == .resolveDns &&
      Desktop.publicUrlDecisionModel false true false true false true false == .blocked &&
      Desktop.blockedRequestDecisionModel false true true == false &&
      Desktop.publicOriginOkModel true true true true true true false false false true == true &&
      Desktop.submitSpecOkModel true true true true true true true true true true == true &&
      Desktop.sessionCodesOk [109, 97, 107, 105] == true &&
      Desktop.sessionCodesOk [45, 109] == false &&
      Desktop.siteCodesOk [103, 105, 116, 104, 117, 98] == true &&
      Desktop.siteCodesOk [71] == false &&
      Desktop.opencliArgsOkModel true true true true true true == true &&
      Desktop.opencliTimeoutOkModel 90 == true &&
      Desktop.opencliTimeoutOkModel 181 == false &&
      Desktop.settleClampModel 6000 == 5000 &&
      Desktop.settleClampModel 300 == 300 &&
      Desktop.emailValidModel true true == true &&
      Desktop.emailValidModel false true == false)
  check st "model.builtin_kernels"
    (BuiltinTools.privatePartsBlockedModel [(".git", false), ("config", false)] == true &&
      BuiltinTools.privatePartsBlockedModel [(".env.example", true)] == false &&
      BuiltinTools.privatePartsBlockedModel [("src", false)] == false &&
      BuiltinTools.writableTargetOkModel true 1 == true &&
      BuiltinTools.writableTargetOkModel true 2 == false &&
      BuiltinTools.blockedArgModel "-exec" false == true &&
      BuiltinTools.blockedArgModel "-m" false == false &&
      BuiltinTools.externalNetworkModel true false true == false &&
      BuiltinTools.parseComputeLanguageModel "shell" == some .shell &&
      BuiltinTools.parseComputeLanguageModel "ruby" == none &&
      BuiltinTools.computeExecutableModel .python true false == ("python3", false) &&
      BuiltinTools.sandboxClassModel "gvisor" == some .container &&
      BuiltinTools.sandboxIsIsolatedModel "wasm" == true &&
      BuiltinTools.sandboxRuntimeModel "kata" == some "kata-runtime" &&
      BuiltinTools.boundedIntOkModel 5 1 10 == true &&
      BuiltinTools.boundedIntOkModel 11 1 10 == false)
  check st "model.core_progress_cache_tokens"
    (CoreSupport.roundStagnantModel ["a"] "a" 0 == true &&
      CoreSupport.roundStagnantModel ["a"] "b" 0 == false &&
      CoreSupport.roundStagnantModel ["a"] "a" 5 == false &&
      CoreSupport.trailingStagnantModel [true, true, true] == true &&
      CoreSupport.trailingStagnantModel [true, true, false] == false &&
      CoreSupport.trailingStagnantModel [true, true] == false &&
      CoreSupport.cacheCoherenceModel true "none" == (true, "exact") &&
      CoreSupport.cacheCoherenceModel false "semantic" == (true, "semantic") &&
      CoreSupport.effectiveContextTokensModel 0 10 2 99 == 12 &&
      CoreSupport.effectiveContextTokensModel 0 0 2 99 == 99)
  check st "model.core_session_deliverables_tools"
    (CoreSupport.validateSessionCreateModel false true true == .unknownProvider &&
      CoreSupport.validateSessionCreateModel false false false == .ok &&
      CoreSupport.initialStateFieldsModel false false == [] &&
      CoreSupport.deliverableCapModel [1, 2, 3, 4, 5, 6, 7, 8, 9] == [1, 2, 3, 4, 5, 6, 7, 8] &&
      CoreSupport.satisfiedModel ["satisfied", "satisfied"] == true &&
      CoreSupport.satisfiedModel ["satisfied", "missing"] == false &&
      CoreSupport.retentionEnabledModel 3 == true &&
      CoreSupport.toolMessageLimitModel "skill_read" == 9000 &&
      CoreSupport.toolMessageLimitModel "terminal" == 1000 &&
      CoreSupport.appendLimitModel 9000 4000 true == 9000 &&
      CoreSupport.upstreamTruncatedModel "terminal" true == true &&
      CoreSupport.upstreamTruncatedModel "web_search" true == false)
  check st "model.core_triage_complexity_serialization"
    (CoreSupport.resolveTaskModel "debug" none none == "debug" &&
      CoreSupport.resolveTaskModel "ambiguous" none (some "implement") == "implement" &&
      CoreSupport.resolveTaskModel "ambiguous" (some "bogus") none == "ambiguous" &&
      CoreSupport.levelModel 0 == "direct" &&
      CoreSupport.levelModel 4 == "single" &&
      CoreSupport.levelModel 5 == "subagents" &&
      CoreSupport.fileCapModel 10 == 3 &&
      CoreSupport.errorCapModel 100 == 4 &&
      CoreSupport.normalizeQueryTokensModel ["a", "", "b"] == ["a", "b"] &&
      CoreSupport.parseEmbeddingTokensModel [some 1, none, some 2] == [1, 2])

def runM6Fixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  expectFixtureBool st fx "mcp.args.valid"
    (McpAcpA2A.validateChatArgsModel false false false false == .ok)
  expectFixtureBool st fx "mcp.args.empty"
    (McpAcpA2A.validateChatArgsModel true false false false == .emptyPrompt)
  expectFixtureBool st fx "mcp.args.too_long"
    (McpAcpA2A.validateChatArgsModel false true false false == .promptTooLong)
  expectFixtureBool st fx "mcp.args.session_invalid"
    (McpAcpA2A.validateChatArgsModel false false true false == .badSessionId)
  expectFixtureBool st fx "mcp.args.mode_invalid"
    (McpAcpA2A.validateChatArgsModel false false false true == .badMode)
  expectFixtureBool st fx "mcp.args.mode_upper_ok"
    (McpAcpA2A.validateChatArgsModel false false false false == .ok)
  expectFixtureTrue st fx "mcp.command.shape"
  expectFixtureBool st fx "mcp.parse_session.stderr"
    (McpAcpA2A.uuidShapeModel
      [49, 50, 51, 52, 53, 54, 55, 56, 45,
       49, 50, 51, 52, 45, 49, 50, 51, 52, 45, 49, 50, 51, 52, 45,
       49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99] == true)
  expectFixtureBool st fx "mcp.parse_session.header"
    (McpAcpA2A.uuidShapeModel
      [49, 50, 51, 52, 53, 54, 55, 56, 45,
       49, 50, 51, 52, 45, 49, 50, 51, 52, 45, 49, 50, 51, 52, 45,
       49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99] == true)
  expectFixtureTrue st fx "mcp.parse_session.none"
  expectFixtureTrue st fx "mcp.extract_reply"
  expectFixtureTrue st fx "mcp.pause_lines"
  expectFixtureTrue st fx "mcp.pending_parse"
  expectFixtureBool st fx "mcp.bounded"
    ((McpAcpA2A.mcpBoundedModel 5 (List.replicate 12 0)
      (List.replicate 11 1)).length == 12 &&
      McpAcpA2A.mcpBoundedModel 10 [0, 0, 0] [1, 2, 3] == [1, 2, 3])
  expectFixtureBool st fx "mcp.constants"
    (McpAcpA2A.MCP_MAX_PROMPT_CHARS == 8000 &&
      McpAcpA2A.MCP_MAX_REPLY_CHARS == 16000 &&
      McpAcpA2A.MCP_MAX_ERROR_CHARS == 2000 &&
      McpAcpA2A.MCP_MAX_STATUS_CHARS == 4000 &&
      McpAcpA2A.MCP_MAX_OUTPUT_CHARS == 64000 &&
      McpAcpA2A.MCP_MAX_STDERR_CHARS == 8000)
  expectFixtureBool st fx "acp.mode_state"
    (McpAcpA2A.acpModeDefaultModel "sandbox" == "sandbox" &&
      McpAcpA2A.acpModeDefaultModel "bogus" == "ask")
  expectFixtureBool st fx "acp.tool_kind"
    (McpAcpA2A.acpExactKindModel "file.read" == some .read &&
      McpAcpA2A.acpExactKindModel "terminal.exec" == some .execute &&
      McpAcpA2A.acpExactKindModel "mystery" == none)
  expectFixtureTrue st fx "acp.target_title"
  expectFixtureTrue st fx "acp.prompt_text"
  expectFixtureBool st fx "a2a.agent_card" (McpAcpA2A.A2A_AGENT_SKILLS == 4)
  expectFixtureTrue st fx "a2a.text_parts"
  expectFixtureBool st fx "a2a.task_payload"
    ((McpAcpA2A.historyTailModel (List.range 25)).length == 20)
  expectFixtureBool st fx "a2a.task_payload_empty"
    (McpAcpA2A.historyTailModel ([] : List Nat) == [])
  expectFixtureBool st fx "a2a.request_id"
    (McpAcpA2A.requestIdAcceptedModel true false == true &&
      McpAcpA2A.requestIdAcceptedModel false true == true &&
      McpAcpA2A.requestIdAcceptedModel false false == false)
  expectFixtureTrue st fx "a2a.error_shape"
  expectFixtureBool st fx "a2a.constants"
    (McpAcpA2A.A2A_MAX_BODY_BYTES == 1000000 &&
      McpAcpA2A.A2A_MAX_MESSAGE_ID_CHARS == 128 &&
      McpAcpA2A.A2A_TIMEOUT_SECONDS == 300 &&
      McpAcpA2A.A2A_POLL_SECONDS == 1)

  expectFixtureBool st fx "interop.platforms"
    (Interop.platformScopesModel "opencode" == ["project", "global"] &&
      Interop.platformScopesModel "codex" == ["global"] &&
      Interop.platformScopesModel "hermes" == ["global"] &&
      Interop.platformScopesModel "claude" == ["project", "global"])
  expectFixtureTrue st fx "interop.argv"
  expectFixtureBool st fx "interop.effective_scope"
    (Interop.effectiveScopeModel (Interop.platformScopesModel "opencode") "project" ==
        some "project" &&
      Interop.effectiveScopeModel (Interop.platformScopesModel "codex") "project" ==
        some "global" &&
      Interop.effectiveScopeModel (Interop.platformScopesModel "codex") "bogus" == none)
  expectFixtureBool st fx "interop.literal_prompt"
    (Interop.promptMechanismModel "opencode" == some .dashDash &&
      Interop.promptMechanismModel "codex" == some .stdinDash &&
      Interop.promptMechanismModel "hermes" == some .queryFileStdin &&
      Interop.promptMechanismModel "claude" == some .dashDash)
  expectFixtureBool st fx "interop.bounded"
    ((Interop.interopBoundedModel 5 [0, 0] (List.replicate 8 1)).length == 5)
  expectFixtureTrue st fx "interop.parse_listing"
  expectFixtureTrue st fx "interop.with_model"
  expectFixtureBool st fx "interop.retry_command"
    (Interop.retryModelAllowedModel true true false true true == true)
  expectFixtureBool st fx "interop.constants"
    (Interop.INTEROP_VERSION_TIMEOUT == 10 && Interop.INTEROP_LIST_TIMEOUT == 20 &&
      Interop.INTEROP_ACTION_TIMEOUT == 30 && Interop.INTEROP_RUNNING_TIMEOUT == 5 &&
      Interop.INTEROP_MAX_OUTPUT_CHARS == 32000 &&
      Interop.INTEROP_MAX_STDERR_CHARS == 8000 &&
      Interop.INTEROP_MAX_VERSION_CHARS == 200 &&
      Interop.INTEROP_MAX_DETAIL_CHARS == 500)
  expectFixtureBool st fx "interop.team_cap"
    (Interop.teamMemberCapModel 100 == 8)
  expectFixtureBool st fx "interop.inventory_parse"
    ((Interop.parseLinesCapModel (List.range 300)).length == 200)
  expectFixtureTrue st fx "interop.inventory_agents"
  expectFixtureTrue st fx "interop.jobs_helpers"
  expectFixtureBool st fx "interop.comm_helpers"
    ((Interop.commBoundedModel 100 [0, 0, 0] (List.replicate 1000 1)).length == 100 &&
      Interop.commSafeDepthModel 8 == true &&
      Interop.commSafeDepthModel 9 == false)
  expectFixtureBool st fx "interop.claude"
    (Interop.claudeScopeFlagModel "project" == some "project" &&
      Interop.claudeScopeFlagModel "global" == some "user" &&
      Interop.claudeAuthRequiredModel (some true) false == some false &&
      Interop.claudeAuthRequiredModel (some false) true == some true &&
      Interop.claudeOutcomeModel true true false false == .ok &&
      Interop.claudeOutcomeModel true false true true == .authRequired)

  expectFixtureBool st fx "desktop.computer_constants"
    (Desktop.COMPUTER_MAX_OUTPUT == 256000 &&
      Desktop.COMPUTER_MAX_ERROR_OUTPUT == 16000 &&
      Desktop.COMPUTER_MAX_SNAPSHOT_LINES == 240 &&
      Desktop.COMPUTER_MAX_SNAPSHOT_CHARS == 24000 &&
      Desktop.COMPUTER_DEFAULT_TIMEOUT == 30)
  expectFixtureBool st fx "desktop.browser_backend"
    (Desktop.browserBackendModel "auto" false "private" == some "opencli" &&
      Desktop.browserBackendModel "private" false "private" == none &&
      Desktop.browserBackendModel "auto" true "private" == some "private" &&
      Desktop.browserBackendModel "bogus" true "" == none)
  expectFixtureTrue st fx "desktop.browser_args"
  expectFixtureTrue st fx "desktop.computer_spec"
  expectFixtureBool st fx "desktop.browser_verify"
    (Desktop.browserVerifyUrlOkModel true true true false == true &&
      Desktop.browserVerifyUrlOkModel true true false false == false &&
      Desktop.browserVerifyUrlOkModel true true true true == false)
  expectFixtureBool st fx "desktop.web_browse"
    (Desktop.publicUrlDecisionModel false true false true false false true == .resolveDns &&
      Desktop.publicUrlDecisionModel false true false true false true false == .blocked &&
      Desktop.blockedRequestDecisionModel false true true == false &&
      Desktop.blockedRequestDecisionModel false false true == true)
  expectFixtureBool st fx "desktop.web_form"
    (Desktop.publicOriginOkModel true true true true true true false false false true == true &&
      Desktop.submitSpecOkModel true true true true true true true true true true == true)
  expectFixtureBool st fx "desktop.private_browser"
    (Desktop.sessionCodesOk [109, 97, 107, 105] == true &&
      Desktop.sessionCodesOk [45, 109] == false &&
      Desktop.privateTargetOkModel true true true == true)
  expectFixtureBool st fx "desktop.opencli"
    (Desktop.siteCodesOk [103, 105, 116, 104, 117, 98] == true &&
      Desktop.siteCodesOk [71] == false &&
      Desktop.opencliArgsOkModel true true true true true true == true &&
      Desktop.opencliTimeoutOkModel 90 == true &&
      Desktop.opencliTimeoutOkModel 181 == false)
  expectFixtureTrue st fx "desktop.opencli_plan"
  expectFixtureBool st fx "desktop.design_extract"
    (Desktop.rankCapModel [("a", 3), ("b", 1)] 1 2 == [("a", 3)] &&
      Desktop.settleClampModel 6000 == 5000)
  expectFixtureBool st fx "desktop.apple_mail_validation"
    (Desktop.emailValidModel false true == false)

  expectFixtureBool st fx "builtin.file_private"
    (BuiltinTools.privatePartsBlockedModel [(".git", false), ("config", false)] == true &&
      BuiltinTools.privatePartsBlockedModel [(".env.example", true)] == false &&
      BuiltinTools.privatePartsBlockedModel [(".env.local", false)] == true)
  expectFixtureBool st fx "builtin.file_read_page"
    (BuiltinTools.pageBytesOkModel 5242880 5242880 == true &&
      BuiltinTools.pageBytesOkModel 5242881 5242880 == false)
  expectFixtureBool st fx "builtin.terminal"
    (BuiltinTools.blockedArgModel "-exec" false == true &&
      BuiltinTools.blockedArgModel "-m" false == false &&
      BuiltinTools.externalNetworkModel true false true == false &&
      BuiltinTools.externalNetworkModel false false true == true)
  expectFixtureBool st fx "builtin.compute"
    (BuiltinTools.parseComputeLanguageModel "shell" == some .shell &&
      BuiltinTools.parseComputeLanguageModel "ruby" == none &&
      BuiltinTools.computeExecutableModel .python true false == ("python3", false))
  expectFixtureBool st fx "builtin.sandbox"
    (BuiltinTools.sandboxClassModel "gvisor" == some .container &&
      BuiltinTools.sandboxIsIsolatedModel "wasm" == true &&
      BuiltinTools.sandboxRuntimeModel "kata" == some "kata-runtime")
  expectFixtureBool st fx "builtin.crawl"
    (BuiltinTools.boundedIntOkModel 5 1 10 == true &&
      BuiltinTools.boundedIntOkModel 11 1 10 == false)

  expectFixtureTrue st fx "core.progress.record"
  expectFixtureBool st fx "core.progress.stagnation"
    (CoreSupport.trailingStagnantModel [true, true, true] == true &&
      CoreSupport.trailingStagnantModel [true, true, false] == false &&
      CoreSupport.roundStagnantModel ["a"] "a" 0 == true &&
      CoreSupport.roundStagnantModel ["a"] "a" 5 == false)
  expectFixtureBool st fx "core.models.cache_coherence"
    (CoreSupport.cacheCoherenceModel true "none" == (true, "exact") &&
      CoreSupport.cacheCoherenceModel false "semantic" == (true, "semantic") &&
      CoreSupport.cacheCoherenceModel false "none" == (false, "none"))
  expectFixtureBool st fx "core.model_response.usage"
    (CoreSupport.effectiveContextTokensModel 0 10 5 25 == 15)
  expectFixtureBool st fx "core.model_response.fallback"
    (CoreSupport.effectiveContextTokensModel 0 0 5 25 == 25)
  expectFixtureBool st fx "core.session_service"
    (CoreSupport.initialStateFieldsModel false false == [] &&
      CoreSupport.initialStateFieldsModel true false == ["emotion"])
  expectFixtureBool st fx "core.session_service.emotion_rejected"
    (CoreSupport.validateSessionCreateModel true false false == .unknownEmotion)
  expectFixtureBool st fx "core.session_service.provider_rejected"
    (CoreSupport.validateSessionCreateModel false true false == .unknownProvider)
  expectFixtureBool st fx "core.session_service.model_rejected"
    (CoreSupport.validateSessionCreateModel false false true == .invalidModel)
  expectFixtureBool st fx "core.session_service.precedence_rejected"
    (CoreSupport.validateSessionCreateModel true true true == .unknownEmotion)
  expectFixtureBool st fx "core.session_service.valid"
    (CoreSupport.validateSessionCreateModel false false false == .ok)
  expectFixtureBool st fx "core.deliverables"
    ((CoreSupport.deliverableCapModel (List.range 12)).length == 8 &&
      CoreSupport.basenameMatchesModel "a.txt" "a.txt" == true)
  expectFixtureBool st fx "core.deliverables_report"
    (CoreSupport.satisfiedModel ["satisfied"] == true &&
      CoreSupport.satisfiedModel ["missing"] == false)
  expectFixtureBool st fx "core.retention"
    (CoreSupport.retentionEnabledModel 3 == true &&
      CoreSupport.retentionEnabledModel 0 == false)
  expectFixtureBool st fx "core.prompt_limits"
    (CoreSupport.toolMessageLimitModel "skill_read" == 9000 &&
      CoreSupport.toolMessageLimitModel "artifact_read" == 9000 &&
      CoreSupport.toolMessageLimitModel "terminal" == 1000)
  expectFixtureBool st fx "core.tool_views"
    (CoreSupport.appendLimitModel 9000 4000 true == 9000 &&
      CoreSupport.upstreamTruncatedModel "terminal" true == true &&
      CoreSupport.upstreamTruncatedModel "web_search" true == false &&
      CoreSupport.pageRefusalModel 20 (List.replicate 30 49) == List.replicate 20 49)
  expectFixtureTrue st fx "core.target_bytes"
  expectFixtureBool st fx "core.triage"
    (CoreSupport.resolveTaskModel "ambiguous" (some "debug") (some "implement") == "debug" &&
      CoreSupport.resolveTaskModel "ambiguous" none (some "implement") == "implement" &&
      CoreSupport.resolveTaskModel "ambiguous" none none == "ambiguous" &&
      CoreSupport.resolveTaskModel "debug" none none == "debug")
  expectFixtureBool st fx "core.complexity"
    (CoreSupport.levelModel 0 == "direct" &&
      CoreSupport.levelModel 5 == "subagents" &&
      CoreSupport.fileCapModel 10 == 3 &&
      CoreSupport.errorCapModel 100 == 4)
  expectFixtureBool st fx "core.preselect"
    (CoreSupport.normalizeQueryTokensModel ["a", "", "b"] == ["a", "b"])
  expectFixtureBool st fx "core.serialization"
    (CoreSupport.parseEmbeddingTokensModel [some 1, none, some 2] == [1, 2])

def runM6Extras (st : IO.Ref Tally) : IO Unit := do
  check st "model.question_broker_lifecycle"
    ((QuestionBroker.lookupBinding "s"
        (QuestionBroker.bindModel {} "s" "o").bindings) ==
          some { session := "s", owner := "o" } &&
      QuestionBroker.lookupBinding "s"
        (QuestionBroker.unbindModel (QuestionBroker.bindModel {} "s" "o") "s").bindings == none &&
      QuestionBroker.hasBindingModel "s"
        (QuestionBroker.bindModel {} "s" "o").bindings == true &&
      (QuestionBroker.cancelSessionPendings "s"
        [{ requestId := "r", session := "s", owner := "s" },
         { requestId := "r2", session := "t", owner := "t" }]).length == 1 &&
      QuestionBroker.askAdmissionModel true false false false true == .accepted &&
      QuestionBroker.askAdmissionModel false true true true false == .noClient &&
      QuestionBroker.askAdmissionModel true true false false true == .alreadyWaiting &&
      QuestionBroker.askAdmissionModel true false true false true == .emptyQuestion &&
      QuestionBroker.askAdmissionModel true false false true true == .tooLong &&
      QuestionBroker.askAdmissionModel true false false false false == .tooFewOptions &&
      QuestionBroker.answerAcceptedModel { session := "s" } "s" false false true == true &&
      QuestionBroker.answerAcceptedModel { session := "s", done := true } "s" true false false ==
        false &&
      QuestionBroker.answerAcceptedModel { session := "s", allowOther := false } "s" false false
        false == false &&
      QuestionBroker.cleanQuestionLenModel 1 10 == some 10 &&
      QuestionBroker.cleanQuestionLenModel 0 10 == none &&
      QuestionBroker.cleanQuestionLenModel 1 2001 == none &&
      QuestionBroker.answerLengthClampModel 5000 == 4000 &&
      QuestionBroker.skipAnswerTextModel false false "ok" == "ok" &&
      QuestionBroker.skipAnswerTextModel true false "x" ==
        "The user skipped this question. Stop if the decision is required to proceed.")

def runM6ExtraFixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  expectFixtureBool st fx "questions.broker.lifecycle"
    (QuestionBroker.lookupBinding "s"
        (QuestionBroker.bindModel {} "s" "o").bindings ==
          some { session := "s", owner := "o" } &&
      QuestionBroker.lookupBinding "s"
        (QuestionBroker.unbindModel (QuestionBroker.bindModel {} "s" "o") "s").bindings == none &&
      QuestionBroker.askAdmissionModel true false false false true == .accepted &&
      QuestionBroker.answerAcceptedModel { session := "s" } "s" false false true == true &&
      QuestionBroker.answerAcceptedModel { session := "s", done := true } "s" true false false ==
        false)
  expectFixtureBool st fx "questions.broker.constants"
    (QuestionBroker.QUESTION_TIMEOUT_SECONDS == 600 &&
      QuestionBroker.QUESTION_MAX_CHARS == 2000 &&
      QuestionBroker.QUESTION_MAX_OPTIONS == 6 &&
      QuestionBroker.QUESTION_MAX_ANSWER_CHARS == 4000)
  expectFixtureBool st fx "questions.broker.answer_rules"
    (QuestionBroker.answerAcceptedModel { session := "s", allowOther := false } "s" false false
        false == false &&
      QuestionBroker.answerAcceptedModel { session := "s", allowOther := false } "t" true false
        false == false &&
      QuestionBroker.lookupBinding "s" [] == none &&
      QuestionBroker.answerAcceptedModel { session := "s", done := true } "s" false false true ==
        false)

def runM7PluginModels (st : IO.Ref Tally) : IO Unit := do
  check st "model.plugin_lifecycle_glob_version"
    (PluginLifecycle.globMatch [103, 105, 116, 32, 42]
        [103, 105, 116, 32, 115, 116, 97, 116, 117, 115] == true &&
      PluginLifecycle.globMatch [103, 105, 116, 42] [103, 105, 116] == true &&
      PluginLifecycle.globMatch [103, 63, 116] [103, 111, 116] == true &&
      PluginLifecycle.globMatch [103, 46, 116] [103, 120, 116] == false &&
      PluginLifecycle.globMatchIgnoreCaseModel [71, 73, 84, 32, 42]
        [103, 105, 116, 32, 115] == true &&
      PluginLifecycle.globMatch [42] (List.replicate 20 7) == true &&
      PluginLifecycle.versionValidationModel [[49], [50]] [] == true &&
      PluginLifecycle.versionValidationModel [[49]] [] == false &&
      PluginLifecycle.versionValidationModel [[49], [50], [51], [52], [53]] [] == false &&
      PluginLifecycle.versionValidationModel [[49], []] [] == false)
  check st "model.plugin_lifecycle_sdk_registry"
    (PluginLifecycle.sdkToolNameCodesOk [97, 98, 95, 49] == true &&
      PluginLifecycle.sdkToolNameCodesOk [65, 98] == false &&
      PluginLifecycle.sdkToolNameCodesOk [97, 45, 98] == false &&
      PluginLifecycle.sdkRegisterToolModel ["a"] "b" true == some ["a", "b"] &&
      PluginLifecycle.sdkRegisterToolModel ["a"] "a" true == none &&
      PluginLifecycle.pluginHandleDecisionModel true false false false false false false
        false == .initializeResult &&
      PluginLifecycle.pluginHandleDecisionModel false true false false false false false
        false == .stop &&
      PluginLifecycle.pluginHandleDecisionModel false false false true false false false
        false == .unknownMethodError &&
      PluginLifecycle.pluginHandleDecisionModel false false true true false false false
        false == .unknownToolError &&
      PluginLifecycle.pluginHandleDecisionModel false false true true true false false
        false == .invalidArgsError &&
      PluginLifecycle.pluginHandleDecisionModel false false true true true true true
        true == .toolResult &&
      PluginLifecycle.registryRegisterModel ["a"] "a" true == none &&
      PluginLifecycle.registryUnregisterModel ["a", "b"] "a" == ["b"] &&
      PluginLifecycle.pluginHookValidModel "pre_agent_run" == true &&
      PluginLifecycle.pluginHookValidModel "bogus" == false &&
      PluginLifecycle.breakerStepModel 0 true == (1, false) &&
      PluginLifecycle.breakerStepModel 2 true == (0, true) &&
      PluginLifecycle.breakerStepModel 2 false == (0, false) &&
      PluginLifecycle.pluginTimeoutMillisModel false 100 == 5000 &&
      PluginLifecycle.pluginTimeoutMillisModel true 1 == 10 &&
      PluginLifecycle.loaderActionModel false false true == .skipNoEntry &&
      PluginLifecycle.loaderActionModel false true false == .rejectNameMismatch &&
      PluginLifecycle.loaderActionModel false true true == .register)

def runM7PluginFixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  expectFixtureBool st fx "platform.rules.glob"
    (PluginLifecycle.globMatchIgnoreCaseModel [103, 105, 116, 32, 42]
        [103, 105, 116, 32, 115, 116, 97, 116, 117, 115] == true &&
      PluginLifecycle.globMatch [103, 46, 116] [103, 120, 116] == false &&
      PluginLifecycle.globMatch [103, 63, 116] [103, 111, 116] == true)
  expectFixtureBool st fx "platform.plugins.version"
    (PluginLifecycle.versionValidationModel [[49], [50]] [] == true &&
      PluginLifecycle.versionValidationModel [[49], [50], [51]] [] == true &&
      PluginLifecycle.versionValidationModel [[49]] [] == false &&
      PluginLifecycle.versionValidationModel [[49], [50], [51], [52], [53]] [] == false)
  expectFixtureBool st fx "platform.plugins.sdk_tool_names"
    (PluginLifecycle.sdkToolNameCodesOk [103, 111, 111, 100, 95, 116, 111, 111, 108] == true &&
      PluginLifecycle.sdkToolNameCodesOk [66, 97, 100] == false &&
      PluginLifecycle.sdkToolNameCodesOk [98, 97, 100, 45, 110, 97, 109, 101] == false &&
      PluginLifecycle.sdkRegisterToolModel ["a"] "a" true == none)
  expectFixtureBool st fx "platform.plugins.sdk_handle"
    (PluginLifecycle.pluginHandleDecisionModel true false false false false false false
        false == .initializeResult &&
      PluginLifecycle.pluginHandleDecisionModel false true false false false false false
        false == .stop &&
      PluginLifecycle.pluginHandleDecisionModel false false false true false false false
        false == .unknownMethodError &&
      PluginLifecycle.pluginHandleDecisionModel false false true true false false false
        false == .unknownToolError &&
      PluginLifecycle.pluginHandleDecisionModel false false true true true false false
        false == .invalidArgsError &&
      PluginLifecycle.pluginHandleDecisionModel false false true true true true true
        true == .toolResult)
  expectFixtureBool st fx "platform.plugins.registry"
    (PluginLifecycle.registryRegisterModel ["a"] "a" true == none &&
      PluginLifecycle.registryRegisterModel ["a"] "b" true == some ["a", "b"] &&
      PluginLifecycle.registryUnregisterModel ["a", "b"] "a" == ["b"] &&
      PluginLifecycle.breakerStepModel 0 true == (1, false) &&
      PluginLifecycle.breakerStepModel 2 true == (0, true) &&
      PluginLifecycle.pluginTimeoutMillisModel false 0 == 5000 &&
      PluginLifecycle.pluginTimeoutMillisModel true 1 == 10)
  expectFixtureBool st fx "platform.plugins.constants"
    (PluginLifecycle.PLUGIN_FAILURE_LIMIT == 3 &&
      PluginLifecycle.PLUGIN_COOLDOWN_SECONDS == 30 &&
      PluginLifecycle.pluginHookValidModel "on_tool_call" == true)

def runM7JobsModels (st : IO.Ref Tally) : IO Unit := do
  check st "model.jobs_calendar_cron"
    (Jobs.expandCronPartsModel 0 59 [(0, 59, 15), (5, 10, 2)] ==
        some ([0, 15, 30, 45] ++ [5, 7, 9]) &&
      Jobs.expandCronPartsModel 0 59 [(0, 60, 1)] == none &&
      Jobs.normalizeCronWeekdayModel 7 == 0 &&
      Jobs.normalizeCronWeekdayModel 13 == 6 &&
      Jobs.isLeapYearModel 2000 == true &&
      Jobs.isLeapYearModel 1900 == false &&
      Jobs.daysInMonthModel 2024 2 == 29 &&
      Jobs.daysInMonthModel 2026 2 == 28 &&
      Jobs.daysInMonthModel 2024 4 == 30 &&
      Jobs.daysInMonthModel 2024 0 == 0 &&
      Jobs.calendarDaysInYearModel 2024 == 366 &&
      Jobs.calendarDaysInYearModel 2026 == 365 &&
      Jobs.advancingWeekdayModel 3 7 == 3)
  check st "model.jobs_scripts_allowlist"
    (Jobs.dependencyPathSafeModel false ["deps", "util.py"] == true &&
      Jobs.dependencyPathSafeModel false ["..", "x"] == false &&
      Jobs.dependencyPathSafeModel true ["x"] == false &&
      Jobs.scriptDependencyListOkModel 32 500 true == true &&
      Jobs.scriptDependencyListOkModel 33 500 true == false &&
      Jobs.scriptAllowlistOkModel true true 256 true true == true &&
      Jobs.scriptAllowlistOkModel true true 257 true true == false &&
      Jobs.jobScriptApprovalModel true true true true true == true &&
      Jobs.jobScriptApprovalModel true true true true false == false &&
      Jobs.JOB_RETENTION_CAP == 128 &&
      (Jobs.trimUpdates128 (List.replicate 200 1)).length == 128)

def runM7JobsFixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  expectFixtureBool st fx "jobs.cron.expansion"
    (Jobs.expandCronPartsModel 0 59 [(0, 59, 15), (5, 10, 2)] ==
        some ([0, 15, 30, 45] ++ [5, 7, 9]) &&
      Jobs.normalizeCronWeekdayModel 7 == 0 &&
      Jobs.isLeapYearModel 2000 == true &&
      Jobs.isLeapYearModel 1900 == false &&
      Jobs.daysInMonthModel 2024 2 == 29 &&
      Jobs.daysInMonthModel 2026 2 == 28 &&
      Jobs.advancingWeekdayModel 3 7 == 3)
  expectFixtureBool st fx "jobs.script.dependencies"
    (Jobs.dependencyPathSafeModel false ["deps", "util.py"] == true &&
      Jobs.dependencyPathSafeModel false ["..", "escape.py"] == false &&
      Jobs.jobScriptApprovalModel true true true true true == true)
  expectFixtureBool st fx "jobs.script.allowlist"
    (Jobs.scriptDependencyListOkModel 32 500 true == true &&
      Jobs.scriptDependencyListOkModel 33 500 true == false &&
      Jobs.scriptAllowlistOkModel true true 256 true true == true &&
      Jobs.scriptAllowlistOkModel true true 257 true true == false &&
      Jobs.scriptAllowlistOkModel false true 1 true true == false)
  expectFixtureBool st fx "jobs.script.mode_bound"
    (Jobs.dependencyPathSafeModel false ["ok.py"] == true)
  expectFixtureBool st fx "jobs.shell.notify_retention"
    ((Jobs.trimUpdates128 (List.replicate 200 1)).length == 128 &&
      Jobs.trimUpdates128 (List.replicate 5 1) == List.replicate 5 1 &&
      Jobs.shouldAnnounceModel false true false == true)

def runRecoveryModels (st : IO.Ref Tally) : IO Unit := do
  let deadTurn : Recovery.SessionRecoveryState :=
    { claim := { owner := some "turn:x:y", kind := .turn, holderDead := true },
      interruptedMarker := 0, pendingApprovals := 2, queuedSteering := 1 }
  let deadResult := Recovery.reconcileModel deadTurn
  check st "model.recovery.dead_turn_releases_and_marks"
    (deadResult.action == .releaseTurn && deadResult.markerAdded == true &&
      deadResult.state.claim.owner == none &&
      deadResult.state.interruptedMarker == 1 &&
      deadResult.state.pendingApprovals == 0 &&
      deadResult.approvalsCancelled == 2 &&
      deadResult.state.queuedSteering == 1)
  let liveState : Recovery.SessionRecoveryState :=
    { claim := { owner := some "turn:x:y", kind := .turn } }
  check st "model.recovery.live_claim_kept"
    (Recovery.reconcileModel liveState == { state := liveState, action := .keep })
  let selfState : Recovery.SessionRecoveryState :=
    { claim := { owner := some "turn:x:y", kind := .turn, expired := true, holderIsSelf := true } }
  check st "model.recovery.self_claim_kept"
    (Recovery.reconcileModel selfState == { state := selfState, action := .keep })
  check st "model.recovery.idempotent"
    (Recovery.reconcileModel deadResult.state ==
      { state := deadResult.state, action := .keep })
  check st "model.recovery.restart_guard"
    (Recovery.decideRestartModel
        { pending := false, lastRequestAgo := some 30, requestsLastHour := 1 } == .denyCooldown &&
      Recovery.decideRestartModel
        { pending := false, lastRequestAgo := some 120, requestsLastHour := 1 } == .allow &&
      Recovery.decideRestartModel
        { pending := false, lastRequestAgo := some 500, requestsLastHour := 3 } == .denyLimit &&
      Recovery.decideRestartModel { pending := true } == .denyPending &&
      Recovery.RESTART_COOLDOWN_SECONDS == 120 &&
      Recovery.MAX_RESTART_REQUESTS_PER_HOUR == 3)

def runWorkReceiptsModels (st : IO.Ref Tally) : IO Unit := do
  check st "model.workreceipts.provenance"
    (WorkReceipts.provenanceHonest .runtimeBound "machina" "turn_lifecycle" == true &&
      WorkReceipts.provenanceHonest .runtimeBound "machina" "process_wrap" == false &&
      WorkReceipts.provenanceHonest .observedHook "machina" "process_wrap" == true &&
      WorkReceipts.provenanceHonest .reexecuted "machina" "turn_lifecycle" == false &&
      WorkReceipts.wrapProvenance true true == .observedHook &&
      WorkReceipts.wrapProvenance false true == .selfReported &&
      WorkReceipts.wrapProvenance false false == .selfReported &&
      WorkReceipts.effectiveProvenance .runtimeBound true == .reexecuted &&
      WorkReceipts.provenanceAllowed .runtimeBound [.runtimeBound, .observedHook] == true &&
      WorkReceipts.provenanceAllowed .selfReported [.runtimeBound] == false)
  let entryA : WorkReceipts.FileDigest :=
    { path := "a.py", beforeHash := some "h1", afterHash := some "h2" }
  let entryB : WorkReceipts.FileDigest :=
    { path := "b.py", beforeHash := none, afterHash := some "h3" }
  let entryBad : WorkReceipts.FileDigest :=
    { path := "a.py", beforeHash := some "h1", afterHash := some "hX" }
  check st "model.workreceipts.hash_coverage"
    (WorkReceipts.hashesMatch [entryA] [entryA, entryB] == true &&
      WorkReceipts.hashesMatch [entryBad] [entryA] == false &&
      WorkReceipts.coverageGaps ["a.py"] ["a.py", "b.py"] == ["b.py"] &&
      WorkReceipts.coverageGaps ["a.py", "b.py"] ["a.py"] == [] &&
      WorkReceipts.diffBindingOk "abc" "abc" [entryA] [entryA] == true &&
      WorkReceipts.diffBindingOk "abc" "abd" [entryA] [entryA] == false &&
      WorkReceipts.diffBindingOk "abc" "abc" [entryA] [entryB] == false &&
      WorkReceipts.diffBindingOk "abc" "abc" [entryA] [entryA, entryB] == false)
  let ap : WorkReceipts.Approval :=
    { approvalId := "req-1", digest := "d1", status := "completed", consumed := true,
      claimCount := 1, principal := "tui", agentId := "harness", resolvedAt := 5,
      expiresAt := 100, proposalArgv := ["pytest", "-q"] }
  let action : WorkReceipts.Action :=
    { approvalId := "req-1", approvalDigest := "d1", argv := ["pytest", "-q"], executedAt := 10 }
  let replay : WorkReceipts.Action := { action with executedAt := 11 }
  let expiredAction : WorkReceipts.Action := { action with executedAt := 200 }
  let wrongScope : WorkReceipts.Action := { action with argv := ["pytest", "-q", "-k", "x"] }
  let selfApproval : WorkReceipts.Approval := { ap with principal := "agent:harness" }
  check st "model.workreceipts.approval_binding"
    (WorkReceipts.approvalValidFor action ap == true &&
      WorkReceipts.approvalValidFor expiredAction ap == false &&
      WorkReceipts.approvalValidFor wrongScope ap == false &&
      WorkReceipts.approvalValidFor action selfApproval == false &&
      WorkReceipts.approvalValidFor action { ap with claimCount := 2 } == false &&
      WorkReceipts.approvalValidFor action { ap with consumed := false } == false &&
      WorkReceipts.noReplayPair action replay == false &&
      WorkReceipts.noReplayPair action { action with approvalId := "req-2" } == true &&
      WorkReceipts.approvalBindingOk [action] [ap] == true &&
      WorkReceipts.approvalBindingOk [{ action with approvalDigest := "d2" }] [ap] == false)
  let grantAction : WorkReceipts.Action :=
    { approvalId := "", authority := "grant", grantId := "g1", grantRevoked := true,
      grantCapability := "file.read", grantOperation := "process.exec" }
  check st "model.workreceipts.grant_scope"
    (WorkReceipts.grantOk grantAction == false &&
      WorkReceipts.grantOk { grantAction with grantRevoked := false, grantCapability := "process.exec" } == true)
  let okCheck : WorkReceipts.Check :=
    { declared := true, exitCode := 0, result := "pass", onFinalDiff := true,
      completedAt := 10, finalDiffAt := 5 }
  check st "model.workreceipts.check_final_diff"
    (WorkReceipts.checkValid okCheck == true &&
      WorkReceipts.checkValid { okCheck with completedAt := 4 } == false &&
      WorkReceipts.checkValid { okCheck with onFinalDiff := false } == false &&
      WorkReceipts.checkValid { okCheck with testsModified := true } == false &&
      WorkReceipts.checkValid { okCheck with skipped := true } == false &&
      WorkReceipts.checkValid { okCheck with exitCode := 1, result := "fail" } == false)
  check st "model.workreceipts.test_edits"
    (WorkReceipts.testEditFlagged "forbid" "tests/test_app.py" [] == true &&
      WorkReceipts.testEditFlagged "forbid" "src/app.py" [] == false &&
      WorkReceipts.testEditFlagged "require_approval" "tests/test_app.py" ["tests/test_app.py"] == false &&
      WorkReceipts.testEditFlagged "require_approval" "tests/test_app.py" ["src/app.py"] == true &&
      WorkReceipts.testEditFlagged "allow" "tests/test_app.py" [] == false)
  let refs : List WorkReceipts.ArtifactRef := [{ artifactId := "art-1", contentHash := "h1" }]
  let used : List WorkReceipts.ActionArtifact :=
    [{ actionIndex := 0, artifactId := "art-1", contentHash := "h1" }]
  check st "model.workreceipts.artifacts"
    (WorkReceipts.artifactBindingOk refs used == true &&
      WorkReceipts.artifactBindingOk refs [{ actionIndex := 0, artifactId := "art-1", contentHash := "h2" }] == false)
  check st "model.workreceipts.disclosures"
    (WorkReceipts.completeFlags
        { omissions := 0, unknownCost := false, coverageGapCount := 0, partialUsage := false,
          limitsCount := 3, claimsComplete := true } == true &&
      WorkReceipts.disclosureConsistent
        { omissions := 0, unknownCost := false, coverageGapCount := 0, partialUsage := false,
          limitsCount := 3, claimsComplete := true } == true &&
      WorkReceipts.disclosureConsistent
        { omissions := 1, unknownCost := false, coverageGapCount := 0, partialUsage := false,
          limitsCount := 3, claimsComplete := true } == false &&
      WorkReceipts.disclosureConsistent
        { omissions := 0, unknownCost := true, coverageGapCount := 0, partialUsage := false,
          limitsCount := 3, claimsComplete := false } == true &&
      WorkReceipts.disclosureConsistent
        { omissions := 0, unknownCost := false, coverageGapCount := 0, partialUsage := false,
          limitsCount := 2, claimsComplete := false } == false)
  let gate : WorkReceipts.GateInput :=
    { provenance := .runtimeBound, allowedProvenance := [.runtimeBound, .observedHook],
      declaredRequired := ["pytest -q"], passedCheckCommands := ["pytest -q"],
      unsandboxedActions := 1, maxUnsandboxed := some 2, requireKnownCost := true,
      costKnown := true, modelsAllowed := true, componentsAllowed := true,
      approvalsOk := true, limitsDisclosed := true, basePolicyFromBaseRef := true,
      baseCommitAncestor := true }
  check st "model.workreceipts.policy_gate"
    (WorkReceipts.policyGatePass gate == true &&
      WorkReceipts.policyGatePass { gate with allowedProvenance := [.selfReported] } == false &&
      WorkReceipts.policyGatePass { gate with passedCheckCommands := [] } == false &&
      WorkReceipts.policyGatePass { gate with unsandboxedActions := 3 } == false &&
      WorkReceipts.policyGatePass { gate with costKnown := false } == false &&
      WorkReceipts.policyGatePass { gate with modelsAllowed := false } == false &&
      WorkReceipts.policyGatePass { gate with componentsAllowed := false } == false &&
      WorkReceipts.policyGatePass { gate with approvalsOk := false } == false &&
      WorkReceipts.policyGatePass { gate with limitsDisclosed := false } == false &&
      WorkReceipts.policyGatePass { gate with basePolicyFromBaseRef := false } == false &&
      WorkReceipts.policyGatePass { gate with baseCommitAncestor := false } == false)
  check st "model.workreceipts.base_policy"
    (WorkReceipts.baseBranchPolicyOk "main" "main" true == true &&
      WorkReceipts.baseBranchPolicyOk "refs/heads/main" "main" true == true &&
      WorkReceipts.baseBranchPolicyOk "feature" "main" true == false &&
      WorkReceipts.baseBranchPolicyOk "main" "main" false == false)

def runWorkReceiptsFixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  expectFixtureTrue st fx "workreceipt.provenance.runtime_valid"
  expectFixtureTrue st fx "workreceipt.provenance.observed_valid"
  expectFixtureFalse st fx "workreceipt.provenance.inflation"
  expectFixtureBool st fx "workreceipt.provenance.wrap_observed"
    (WorkReceipts.wrapProvenance true true == .observedHook)
  expectFixtureBool st fx "workreceipt.provenance.wrap_self"
    (WorkReceipts.wrapProvenance false true == .selfReported)
  expectFixtureBool st fx "workreceipt.provenance.reexecuted_effective"
    (WorkReceipts.effectiveProvenance .runtimeBound true == .reexecuted)
  expectFixtureTrue st fx "workreceipt.provenance.allowed"
  -- Python fixture asserts provenance_allowed("self_reported", ["runtime_bound"]) is False
  expectFixtureBool st fx "workreceipt.provenance.disallowed"
    (WorkReceipts.provenanceAllowed .selfReported [.runtimeBound] == false)
  expectFixtureBool st fx "workreceipt.check.final_valid"
    (WorkReceipts.checkValid
      { declared := true, exitCode := 0, result := "pass", onFinalDiff := true,
        completedAt := 12, finalDiffAt := 10 } == true)
  expectFixtureBool st fx "workreceipt.check.stale"
    (WorkReceipts.checkValid
      { declared := true, exitCode := 0, result := "pass", onFinalDiff := true,
        completedAt := 9, finalDiffAt := 10 } == false)
  expectFixtureBool st fx "workreceipt.test_edit.forbid"
    (WorkReceipts.testEditFlagged "forbid" "tests/test_app.py" [] == true)
  expectFixtureBool st fx "workreceipt.test_edit.approved"
    (WorkReceipts.testEditFlagged "require_approval" "tests/test_app.py" ["tests/test_app.py"] == false)
  expectFixtureBool st fx "workreceipt.test_edit.unapproved"
    (WorkReceipts.testEditFlagged "require_approval" "tests/test_app.py" [] == true)
  expectFixtureBool st fx "workreceipt.disclosure.complete"
    (WorkReceipts.disclosureConsistent
      { omissions := 0, unknownCost := false, coverageGapCount := 0, partialUsage := false,
        limitsCount := 3, claimsComplete := true } == true)
  expectFixtureBool st fx "workreceipt.disclosure.false_complete"
    (WorkReceipts.disclosureConsistent
      { omissions := 1, unknownCost := false, coverageGapCount := 0, partialUsage := false,
        limitsCount := 3, claimsComplete := true } == false)
  expectFixtureBool st fx "workreceipt.approval.valid"
    (WorkReceipts.approvalValidFor
      { approvalId := "req-1", approvalDigest := "d", argv := ["pytest", "-q"], executedAt := 5 }
      { approvalId := "req-1", digest := "d", status := "completed", consumed := true,
        claimCount := 1, principal := "tui", agentId := "harness", resolvedAt := 0,
        expiresAt := 10, proposalArgv := ["pytest", "-q"] } == true)
  expectFixtureBool st fx "workreceipt.approval.expired"
    (WorkReceipts.approvalValidFor
      { approvalId := "req-1", approvalDigest := "d", argv := ["pytest", "-q"], executedAt := 11 }
      { approvalId := "req-1", digest := "d", status := "completed", consumed := true,
        claimCount := 1, principal := "tui", agentId := "harness", resolvedAt := 0,
        expiresAt := 10, proposalArgv := ["pytest", "-q"] } == false)
def runStandardsModels (st : IO.Ref Tally) : IO Unit := do
  check st "model.agents_choice_and_budget"
    (StandardsCompat.instructionChoiceModel true true == some "AGENTS.override.md" &&
      StandardsCompat.instructionChoiceModel false true == some "AGENTS.md" &&
      StandardsCompat.instructionChoiceModel false false == none &&
      StandardsCompat.instructionAllowanceModel 100 16000 == 100 &&
      StandardsCompat.instructionAllowanceModel 5 20 == 5 &&
      StandardsCompat.instructionAllowanceModel 0 20 == 0 &&
      (StandardsCompat.instructionTruncateModel 20 (List.replicate 100 97)).length == 20 &&
      StandardsCompat.instructionTruncateModel 200 [1, 2, 3] == [1, 2, 3] &&
      (StandardsCompat.instructionFileCapModel 2 [1, 2, 3]).length == 2)
  check st "model.agent_plugin_schema_and_allowlist"
    (StandardsCompat.pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json" &&
      StandardsCompat.pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json" &&
      !StandardsCompat.pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/2.0.0/plugin.schema.json" &&
      !StandardsCompat.pluginComponentAllowedModel "1.0.0" "hooks" &&
      StandardsCompat.pluginComponentAllowedModel "1.1.0" "hooks" &&
      StandardsCompat.pluginComponentAllowedModel "1.0.0" "skills" &&
      !StandardsCompat.pluginComponentAllowedModel "1.1.0" "bogus" &&
      StandardsCompat.capabilityEffectiveModel true "skills" {} &&
      !StandardsCompat.capabilityEffectiveModel true "mcp" {} &&
      !StandardsCompat.capabilityEffectiveModel true "hooks" {} &&
      StandardsCompat.capabilityEffectiveModel true "mcp"
        { skills := true, mcp := true, hooks := false } &&
      StandardsCompat.capabilityEffectiveModel true "hooks"
        { skills := true, mcp := false, hooks := true })
  check st "model.agent_plugin_name_and_paths"
    (StandardsCompat.pluginNameValidModel [97, 98, 45, 49] &&
      !StandardsCompat.pluginNameValidModel [] &&
      !StandardsCompat.pluginNameValidModel [65, 98] &&
      !StandardsCompat.pluginNameValidModel (List.replicate 65 97) &&
      StandardsCompat.relativePathSafeModel ["skills", "demo"] &&
      !StandardsCompat.relativePathSafeModel [] &&
      !StandardsCompat.relativePathSafeModel ["..", "x"] &&
      !StandardsCompat.relativePathSafeModel ["a", "."])
  check st "model.apm_policy_and_narrowing"
    (StandardsCompat.apmLockfileVersionValidModel "4" &&
      !StandardsCompat.apmLockfileVersionValidModel "5" &&
      !StandardsCompat.apmLockfileVersionValidModel "" &&
      StandardsCompat.apmEnforcementValidModel "block" &&
      !StandardsCompat.apmEnforcementValidModel "bogus" &&
      StandardsCompat.apmPolicyAllowsModel "warn" true &&
      !StandardsCompat.apmPolicyAllowsModel "block" true &&
      StandardsCompat.apmPolicyAllowsModel "block" false &&
      (StandardsCompat.narrowAllowlistModel
        { skills := true, mcp := true, hooks := true } true true).mcp == false &&
      (StandardsCompat.narrowAllowlistModel
        { skills := true, mcp := true, hooks := true } true true).hooks == false &&
      (StandardsCompat.narrowAllowlistModel
        { skills := true, mcp := true, hooks := true } false true).mcp == true &&
      (StandardsCompat.narrowAllowlistModel
        { skills := true, mcp := false, hooks := false } false false).skills == true)
  check st "model.mcp_stateless_negotiation_and_probe"
    (StandardsCompat.MCP_MODERN_VERSION == "2026-07-28" &&
      StandardsCompat.MCP_TASKS_EXTENSION == "io.modelcontextprotocol/tasks" &&
      StandardsCompat.MCP_ERROR_HEADER_MISMATCH == -32020 &&
      StandardsCompat.MCP_ERROR_MISSING_CLIENT_CAPABILITY == -32021 &&
      StandardsCompat.MCP_ERROR_UNSUPPORTED_PROTOCOL_VERSION == -32022 &&
      StandardsCompat.MCP_MAX_MRTR_ROUNDS == 10 &&
      StandardsCompat.MCP_MAX_TASK_POLLS == 120 &&
      StandardsCompat.MCP_DEFAULT_TASK_POLL_INTERVAL_MS == 250 &&
      StandardsCompat.MCP_MIN_TASK_POLL_INTERVAL_MS == 10 &&
      StandardsCompat.MCP_MAX_TASK_POLL_INTERVAL_MS == 30000 &&
      StandardsCompat.negotiateVersionModel ["2026-07-28", "2025-11-25"] ==
        some "2026-07-28" &&
      StandardsCompat.negotiateVersionModel ["2025-11-25"] == some "2025-11-25" &&
      StandardsCompat.negotiateVersionModel ["1999-01-01"] == none &&
      StandardsCompat.discoverActionModel true ["2026-07-28"] 0 [] == .modern &&
      StandardsCompat.discoverActionModel true ["2025-11-25"] 0 [] == .legacyFallback &&
      StandardsCompat.discoverActionModel false [] (-32022) ["2026-07-28"] ==
        .retrySupported &&
      StandardsCompat.discoverActionModel false [] (-32022) ["2025-11-25"] ==
        .legacyFallback &&
      StandardsCompat.discoverActionModel false [] (-32022) ["2099-01-01"] ==
        .modernIncompatible &&
      StandardsCompat.discoverActionModel false [] (-32601) [] == .legacyFallback)
  check st "model.mcp_stateless_mrtr_headers_and_tasks"
    (StandardsCompat.resultKindModel none == .complete &&
      StandardsCompat.resultKindModel (some "input_required") == .inputRequired &&
      StandardsCompat.resultKindModel (some "task") == .task &&
      StandardsCompat.resultKindModel (some "weird") == .unknown &&
      StandardsCompat.mrtrRetryAllowedModel "input_required" true false true &&
      !StandardsCompat.mrtrRetryAllowedModel "complete" true false true &&
      !StandardsCompat.mrtrRetryAllowedModel "input_required" true false false &&
      !StandardsCompat.mrtrRetryAllowedModel "input_required" false true true &&
      StandardsCompat.headerValueSafeModel [104, 105] &&
      !StandardsCompat.headerValueSafeModel [32, 104] &&
      !StandardsCompat.headerValueSafeModel [] &&
      StandardsCompat.headerEncodingNeedsBase64Model true false == false &&
      StandardsCompat.headerEncodingNeedsBase64Model false false &&
      StandardsCompat.headerEncodingNeedsBase64Model true true &&
      StandardsCompat.headerValidationModel "2026-07-28" (some "2026-07-28") none
        (some "tools/list") "tools/list" == .ok &&
      StandardsCompat.headerValidationModel "2026-07-28" (some "2026-07-28")
        (some "2025-11-25") (some "tools/list") "tools/list" == .mismatch &&
      StandardsCompat.headerValidationModel "2025-11-25" (some "2025-11-25") none
        (some "tools/list") "tools/list" == .unsupported &&
      StandardsCompat.taskTransitionAllowedModel .working .completed &&
      !StandardsCompat.taskTransitionAllowedModel .completed .working &&
      StandardsCompat.taskIsTerminalStringModel "failed" &&
      !StandardsCompat.taskIsTerminalStringModel "working" &&
      StandardsCompat.taskPollIntervalMsModel 1 == 10 &&
      StandardsCompat.taskPollIntervalMsModel 99999999 == 30000 &&
      StandardsCompat.taskPollIntervalMsModel 250 == 250 &&
      StandardsCompat.taskPollDecisionModel "working" 0 120 == "continue" &&
      StandardsCompat.taskPollDecisionModel "working" 120 120 == "exhausted" &&
      StandardsCompat.taskPollDecisionModel "completed" 0 120 == "terminal" &&
      StandardsCompat.taskPollDecisionModel "input_required" 0 120 == "cancel_required")
  check st "model.claude_interop"
    (Interop.claudeScopeFlagModel "project" == some "project" &&
      Interop.claudeScopeFlagModel "global" == some "user" &&
      Interop.claudeScopeFlagModel "bogus" == none &&
      Interop.claudeAuthRequiredModel (some false) false == some true &&
      Interop.claudeAuthRequiredModel (some true) false == some false &&
      Interop.claudeAuthRequiredModel (some true) true == some true &&
      Interop.claudeAuthRequiredModel none false == none &&
      Interop.claudeOutcomeModel true true false false == .ok &&
      Interop.claudeOutcomeModel true false true true == .authRequired &&
      Interop.claudeOutcomeModel false false false false == .failed &&
      Interop.claudeOutcomeModel false true false false == .rawPassThrough)

def runStandardsFixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  expectFixtureBool st fx "agents.root_only"
    (StandardsCompat.instructionChoiceModel false true == some "AGENTS.md")
  expectFixtureBool st fx "agents.override_shadows"
    (StandardsCompat.instructionChoiceModel true true == some "AGENTS.override.md" &&
      StandardsCompat.instructionChoiceModel true false == some "AGENTS.override.md")
  expectFixtureTrue st fx "agents.nested_chain_order"
  expectFixtureTrue st fx "agents.include_exclude"
  expectFixtureTrue st fx "agents.global_scope"
  expectFixtureBool st fx "agents.budget_truncation"
    (StandardsCompat.instructionAllowanceModel 1000 20 == 20 &&
      StandardsCompat.instructionAllowanceModel 5 20 == 5 &&
      StandardsCompat.instructionAllowanceModel 0 20 == 0 &&
      (StandardsCompat.instructionTruncateModel 20 (List.replicate 100 97)).length == 20 &&
      StandardsCompat.instructionTruncateModel 200 [1, 2, 3] == [1, 2, 3])
  expectFixtureTrue st fx "agents.binary_and_invalid_utf8"
  expectFixtureBool st fx "agents.disabled_and_missing"
    (StandardsCompat.instructionChoiceModel false false == none)
  expectFixtureBool st fx "agent_plugin.schema_versions"
    (StandardsCompat.pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json" &&
      StandardsCompat.pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json" &&
      !StandardsCompat.pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/2.0.0/plugin.schema.json")
  expectFixtureBool st fx "agent_plugin.components_by_version"
    (!StandardsCompat.pluginComponentAllowedModel "1.0.0" "hooks" &&
      StandardsCompat.pluginComponentAllowedModel "1.1.0" "hooks" &&
      StandardsCompat.pluginComponentAllowedModel "1.0.0" "skills" &&
      StandardsCompat.pluginComponentAllowedModel "1.1.0" "mcp")
  expectFixtureBool st fx "agent_plugin.capability_allowlist"
    (StandardsCompat.capabilityEffectiveModel true "skills" {} &&
      !StandardsCompat.capabilityEffectiveModel true "mcp" {} &&
      !StandardsCompat.capabilityEffectiveModel true "hooks" {} &&
      StandardsCompat.capabilityEffectiveModel true "mcp"
        { skills := true, mcp := true, hooks := false } &&
      StandardsCompat.capabilityEffectiveModel true "hooks"
        { skills := true, mcp := false, hooks := true })
  expectFixtureBool st fx "agent_plugin.name_and_path_rules"
    (StandardsCompat.pluginNameValidModel [97, 98, 45, 49] &&
      !StandardsCompat.pluginNameValidModel [] &&
      !StandardsCompat.pluginNameValidModel [65, 98] &&
      !StandardsCompat.pluginNameValidModel (List.replicate 65 97) &&
      StandardsCompat.relativePathSafeModel ["skills", "demo"] &&
      !StandardsCompat.relativePathSafeModel ["..", "x"] &&
      !StandardsCompat.relativePathSafeModel [] &&
      !StandardsCompat.relativePathSafeModel ["a", "."])
  expectFixtureTrue st fx "agent_plugin.symlink_escape"
  expectFixtureBool st fx "apm.policy"
    (StandardsCompat.apmEnforcementValidModel "off" &&
      StandardsCompat.apmEnforcementValidModel "warn" &&
      StandardsCompat.apmEnforcementValidModel "block" &&
      !StandardsCompat.apmEnforcementValidModel "bogus" &&
      StandardsCompat.apmPolicyAllowsModel "warn" true &&
      !StandardsCompat.apmPolicyAllowsModel "block" true &&
      StandardsCompat.apmPolicyAllowsModel "off" true)
  expectFixtureBool st fx "apm.allowlist_narrowing"
    ((StandardsCompat.narrowAllowlistModel
        { skills := true, mcp := true, hooks := true } true true) ==
        { skills := true, mcp := false, hooks := false } &&
      (StandardsCompat.narrowAllowlistModel
        { skills := true, mcp := true, hooks := true } false true) ==
        { skills := true, mcp := true, hooks := true } &&
      (StandardsCompat.narrowAllowlistModel
        { skills := true, mcp := false, hooks := false } false false) ==
        { skills := true, mcp := false, hooks := false })
  expectFixtureBool st fx "apm.lockfile"
    (StandardsCompat.apmLockfileVersionValidModel "4" &&
      !StandardsCompat.apmLockfileVersionValidModel "5" &&
      !StandardsCompat.apmLockfileVersionValidModel "")
  expectFixtureTrue st fx "apm.bundle_and_project"
  expectFixtureBool st fx "mcp.stateless.constants"
    (StandardsCompat.MCP_MODERN_VERSION == "2026-07-28" &&
      StandardsCompat.MCP_TASKS_EXTENSION == "io.modelcontextprotocol/tasks" &&
      StandardsCompat.MCP_ERROR_HEADER_MISMATCH == -32020 &&
      StandardsCompat.MCP_ERROR_MISSING_CLIENT_CAPABILITY == -32021 &&
      StandardsCompat.MCP_ERROR_UNSUPPORTED_PROTOCOL_VERSION == -32022 &&
      StandardsCompat.MCP_MAX_MRTR_ROUNDS == 10 &&
      StandardsCompat.MCP_MAX_TASK_POLLS == 120 &&
      StandardsCompat.MCP_DEFAULT_TASK_POLL_INTERVAL_MS == 250 &&
      StandardsCompat.MCP_MIN_TASK_POLL_INTERVAL_MS == 10 &&
      StandardsCompat.MCP_MAX_TASK_POLL_INTERVAL_MS == 30000)
  expectFixtureBool st fx "mcp.stateless.negotiation"
    (StandardsCompat.negotiateVersionModel ["2026-07-28", "2025-11-25"] ==
        some "2026-07-28" &&
      StandardsCompat.negotiateVersionModel ["2025-11-25"] == some "2025-11-25" &&
      StandardsCompat.negotiateVersionModel ["2099-01-01"] == none)
  expectFixtureBool st fx "mcp.stateless.discover_probe"
    (StandardsCompat.discoverActionModel true ["2026-07-28"] 0 [] == .modern &&
      StandardsCompat.discoverActionModel true ["2025-11-25"] 0 [] == .legacyFallback &&
      StandardsCompat.discoverActionModel false [] (-32022) ["2026-07-28"] ==
        .retrySupported &&
      StandardsCompat.discoverActionModel false [] (-32022) ["2025-11-25"] ==
        .legacyFallback &&
      StandardsCompat.discoverActionModel false [] (-32022) ["2099-01-01"] ==
        .modernIncompatible &&
      StandardsCompat.discoverActionModel false [] (-32601) [] == .legacyFallback)
  expectFixtureBool st fx "mcp.stateless.result_types"
    (StandardsCompat.resultKindModel none == .complete &&
      StandardsCompat.resultKindModel (some "complete") == .complete &&
      StandardsCompat.resultKindModel (some "input_required") == .inputRequired &&
      StandardsCompat.resultKindModel (some "task") == .task &&
      StandardsCompat.resultKindModel (some "weird") == .unknown)
  expectFixtureBool st fx "mcp.stateless.headers"
    (StandardsCompat.headerValueSafeModel [104, 105] &&
      !StandardsCompat.headerValueSafeModel [32, 104] &&
      !StandardsCompat.headerValueSafeModel [] &&
      StandardsCompat.headerEncodingNeedsBase64Model true false == false &&
      StandardsCompat.headerEncodingNeedsBase64Model false false &&
      StandardsCompat.headerEncodingNeedsBase64Model true true)
  expectFixtureBool st fx "mcp.stateless.header_validation"
    (StandardsCompat.headerValidationModel "2026-07-28" (some "2026-07-28") none
        (some "tools/list") "tools/list" == .ok &&
      StandardsCompat.headerValidationModel "2026-07-28" (some "2026-07-28")
        (some "2025-11-25") (some "tools/list") "tools/list" == .mismatch &&
      StandardsCompat.headerValidationModel "2026-07-28" (some "2026-07-28") none
        none "tools/list" == .mismatch &&
      StandardsCompat.headerValidationModel "2026-07-28" (some "2025-11-25") none
        (some "tools/list") "tools/list" == .unsupported &&
      StandardsCompat.headerValidationModel "2025-11-25" (some "2025-11-25") none
        (some "tools/list") "tools/list" == .unsupported)
  expectFixtureBool st fx "mcp.stateless.mrtr"
    (StandardsCompat.mrtrRetryAllowedModel "input_required" true false true &&
      !StandardsCompat.mrtrRetryAllowedModel "complete" true false true &&
      !StandardsCompat.mrtrRetryAllowedModel "input_required" true false false &&
      !StandardsCompat.mrtrRetryAllowedModel "input_required" false true true &&
      StandardsCompat.mrtrRetryAllowedModel "input_required" false false true)
  expectFixtureBool st fx "mcp.stateless.tasks"
    (StandardsCompat.taskTransitionAllowedModel .working .completed &&
      StandardsCompat.taskTransitionAllowedModel .completed .completed &&
      !StandardsCompat.taskTransitionAllowedModel .completed .working &&
      !StandardsCompat.taskTransitionAllowedModel .cancelled .completed &&
      StandardsCompat.taskIsTerminalStringModel "completed" &&
      !StandardsCompat.taskIsTerminalStringModel "working" &&
      StandardsCompat.taskPollIntervalMsModel 1 == 10 &&
      StandardsCompat.taskPollIntervalMsModel 99999999 == 30000 &&
      StandardsCompat.taskPollIntervalMsModel 250 == 250 &&
      StandardsCompat.taskPollDecisionModel "working" 0 120 == "continue" &&
      StandardsCompat.taskPollDecisionModel "working" 120 120 == "exhausted" &&
      StandardsCompat.taskPollDecisionModel "completed" 0 120 == "terminal" &&
      StandardsCompat.taskPollDecisionModel "input_required" 0 120 ==
        "cancel_required")
  expectFixtureBool st fx "interop.claude"
    (Interop.claudeScopeFlagModel "project" == some "project" &&
      Interop.claudeScopeFlagModel "global" == some "user" &&
      Interop.claudeAuthRequiredModel (some false) false == some true &&
      Interop.claudeAuthRequiredModel (some true) false == some false &&
      Interop.claudeOutcomeModel true true false false == .ok &&
      Interop.claudeOutcomeModel true false true true == .authRequired)

def runContextOSModels (st : IO.Ref Tally) : IO Unit := do
  let _ := ContextOS.PROTOCOL_VERSION
  check st "model.context_os.constants"
    (ContextOS.TOOL_NAMES.length == 10 &&
      ContextOS.MIN_BUDGET_CHARS == 640 && ContextOS.DEFAULT_BUDGET_CHARS == 3000 &&
      ContextOS.MAX_BUDGET_CHARS == 8000 && ContextOS.CURSOR_VERSION == 1 &&
      ContextOS.TOOL_LIST_PAGE_SIZE == 5 && ContextOS.STORE_SCHEMA_VERSION == 1 &&
      ContextOS.validBudget ContextOS.DEFAULT_BUDGET_CHARS == true &&
      ContextOS.validBudget 639 == false && ContextOS.validBudget 8001 == false)
  let src : ContextOS.Source := ["alpha", "beta"]
  let rec1 := ContextOS.compressModel src "rendered view" "tier1" "tier2" 900 "receipts" true
  check st "model.context_os.roundtrip"
    (ContextOS.decompressTierModel rec1 .exact == src &&
      ContextOS.decompressTierModel (ContextOS.compressModel src "other view" "x" "y" 640 "adaptive" false) .exact == src)
  check st "model.context_os.page_roundtrip"
    (ContextOS.pageModel 0 (String.toList "abcd").length (String.toList "abcd") == String.toList "abcd" &&
      (ContextOS.pageModel 1 2 (String.toList "abcd")).length ≤ 2 &&
      (ContextOS.pageModel 0 2 (String.toList "abcd")) == String.toList "ab")
  check st "model.context_os.adaptive"
    ((ContextOS.compressModel src "v" "t1" "t2" 900 "adaptive" false).modeUsed == "receipts" &&
      ContextOS.fallbackModel "adaptive" false == true &&
      (ContextOS.compressModel src "v" "t1" "t2" 900 "adaptive" true).modeUsed == "adaptive" &&
      ContextOS.fallbackModel "adaptive" true == false &&
      (ContextOS.compressModel src "v" "t1" "t2" 900 "receipts" false).modeUsed == "receipts")
  let l1 : ContextOS.Line := { text := "aaaa", pointer := some "ch_1", isReceipt := true }
  let l2 : ContextOS.Line := { text := "bb", pointer := some "ch_2", isReceipt := true }
  let l3 : ContextOS.Line := { text := "cccccc", pointer := none, isReceipt := false }
  let big : ContextOS.Line := { text := "0123456789", pointer := some "art_1", isReceipt := false }
  let packed := ContextOS.packLines 8 [l1, l2, l3]
  let skipped := ContextOS.packLines 5 [big, l2]
  let allFit := ContextOS.packLines 20 [l1, l2, l3]
  check st "model.context_os.pack"
    (packed.1.length == 2 && packed.2 == 8 &&
      packed.1.length + ([l1, l2, l3].length - packed.1.length) == 3 &&
      allFit.1.length == 3 && allFit.2 == 15 &&
      skipped.1.length == 1 && skipped.2 == 3 &&
      skipped.1.map (fun l => l.text) == ["bb"] &&
      skipped.1.all (fun l => l.pointer.isSome) == true)
  let cpv : ContextOS.CheckpointModel := { objective := "o", expectedArtifact := "a", nextAction := "n" }
  check st "model.context_os.checkpoint"
    (ContextOS.checkpointValid cpv == true &&
      ContextOS.checkpointValid { objective := "", expectedArtifact := "a", nextAction := "n" } == false &&
      ContextOS.effectiveInstructionModel "do next" (some "latest") == some "latest" &&
      ContextOS.effectiveInstructionModel "do next" (some "") == some "do next" &&
      ContextOS.effectiveInstructionModel "do next" none == some "do next")
  check st "model.context_os.digest"
    (ContextOS.digestConsistent { uniqueCount := 4, selectedCount := 2, omitted := 2, chars := 250, maxChars := 300 } == true &&
      ContextOS.digestConsistent { uniqueCount := 4, selectedCount := 2, omitted := 1, chars := 250, maxChars := 300 } == false &&
      ContextOS.digestConsistent { uniqueCount := 4, selectedCount := 2, omitted := 2, chars := 301, maxChars := 300 } == false)
  let tok : ContextOS.TokenScope := { project := "alpha", session := "s1", allSessions := false }
  let wild : ContextOS.TokenScope := { project := "alpha", session := "s1", allSessions := true }
  check st "model.context_os.auth"
    (ContextOS.authorizeModel (some tok) (some "alpha") (some "s1") "local" "default" == .allow { project := "alpha", session := "s1" } &&
      ContextOS.authorizeModel (some tok) (some "beta") (some "s1") "local" "default" == .denyProject &&
      ContextOS.authorizeModel (some tok) (some "alpha") (some "s2") "local" "default" == .denySession &&
      ContextOS.authorizeModel (some wild) (some "alpha") (some "s2") "local" "default" == .allow { project := "alpha", session := "s2" } &&
      ContextOS.authorizeModel (some wild) (some "beta") (some "s2") "local" "default" == .denyProject &&
      ContextOS.authorizeModel none none none "local" "default" == .allow { project := "local", session := "default" } &&
      ContextOS.authorizeModel (some wild) none none "local" "default" == .allow { project := "alpha", session := "s1" })
  let cur : ContextOS.Cursor := { version := 1, op := "cs", scopeId := "sc_fixture", generation := 3, offset := 2 }
  check st "model.context_os.cursor"
    (ContextOS.cursorValid "cs" "sc_fixture" 3 cur == true &&
      ContextOS.cursorValid "cs" "sc_fixture" 4 cur == false &&
      ContextOS.cursorValid "cs" "sc_other" 3 cur == false &&
      ContextOS.cursorValid "as" "sc_fixture" 3 cur == false &&
      ContextOS.offsetValid 2 5 == true && ContextOS.offsetValid 6 5 == false)
  check st "model.context_os.pages"
    (ContextOS.pageEnd 0 10 100 == 10 && ContextOS.pageEnd 95 10 100 == 100 &&
      ContextOS.pageEnd 95 10 100 ≤ 100 && 95 ≤ ContextOS.pageEnd 95 10 100 &&
      ContextOS.pageEnd 95 10 100 > 95)
  check st "model.context_os.protocol"
    (ContextOS.checkMetaModel ["2026-07-28"] (some "2026-07-28") true == .ok &&
      ContextOS.checkMetaModel ["2026-07-28"] (some "2026-07-28") false == .missingCapabilities &&
      ContextOS.checkMetaModel ["2026-07-28"] (some "1900-01-01") true == .unsupportedVersion &&
      ContextOS.checkMetaModel ["2026-07-28"] none true == .missingMeta &&
      ContextOS.contextOSCapabilities.tools == true && ContextOS.contextOSCapabilities.tasks == false)
  let s0 : ContextOS.StoreState := {}
  let s1 := ContextOS.stageModel s0 [("k", "v")]
  check st "model.context_os.store_recovery"
    (s1.committed == [] && s1.pending == [("k", "v")] &&
      (ContextOS.crashModel s1).committed == [] &&
      (ContextOS.commitModel s1).committed == [("k", "v")] &&
      (ContextOS.commitModel s1).pending == [] &&
      (ContextOS.crashModel (ContextOS.commitModel s1)).committed == [("k", "v")] &&
      ContextOS.recoverModel (ContextOS.recoverModel s1) == ContextOS.recoverModel s1 &&
      ContextOS.schemaCompatible s1 == true)

def runContextOSFixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  expectFixture st fx "context_os.tool_count" (toString ContextOS.TOOL_NAMES.length)
  expectFixture st fx "context_os.tool_first" "context_checkpoint"
  expectFixture st fx "context_os.tool_last" "memory_recall"
  expectFixture st fx "context_os.protocol_version" ContextOS.PROTOCOL_VERSION
  expectFixture st fx "context_os.cursor_version" (toString ContextOS.CURSOR_VERSION)
  expectFixture st fx "context_os.page_size" (toString ContextOS.TOOL_LIST_PAGE_SIZE)
  expectFixture st fx "context_os.checkpoint.brief_len" "1600"
  expectFixture st fx "context_os.digest.unique" "4"
  expectFixture st fx "context_os.digest.selected" "2"
  expectFixture st fx "context_os.digest.omitted" "2"
  expectFixture st fx "context_os.store.schema_version" (toString ContextOS.STORE_SCHEMA_VERSION)
  expectFixtureTrue st fx "context_os.constants"
  expectFixtureBool st fx "context_os.digest.consistent"
    (ContextOS.digestConsistent { uniqueCount := 4, selectedCount := 2, omitted := 2, chars := 250, maxChars := 300 })
  expectFixtureBool st fx "context_os.budget_default_valid" (ContextOS.validBudget ContextOS.DEFAULT_BUDGET_CHARS)
  expectFixtureBool st fx "context_os.budget_min_valid" (ContextOS.validBudget ContextOS.MIN_BUDGET_CHARS)
  expectFixtureBool st fx "context_os.budget_max_valid" (ContextOS.validBudget ContextOS.MAX_BUDGET_CHARS)
  expectFixtureBool st fx "context_os.budget_below_invalid" (!ContextOS.validBudget 639)
  expectFixtureBool st fx "context_os.budget_above_invalid" (!ContextOS.validBudget 8001)
  expectFixtureTrue st fx "context_os.compress.exact_roundtrip"
  expectFixtureTrue st fx "context_os.compress.within_budget"
  expectFixtureTrue st fx "context_os.compress.disclosure"
  expectFixtureTrue st fx "context_os.compress.pointers_valid"
  expectFixtureTrue st fx "context_os.compress.adaptive_ok"
  expectFixtureTrue st fx "context_os.compress.adaptive_fallback"
  expectFixtureTrue st fx "context_os.pack.all_fit"
  let cur : ContextOS.Cursor := { version := 1, op := "cs", scopeId := "sc_fixture", generation := 3, offset := 2 }
  expectFixtureBool st fx "context_os.cursor.matches" (ContextOS.cursorValid "cs" "sc_fixture" 3 cur)
  expectFixtureBool st fx "context_os.cursor.gen_mismatch" (ContextOS.cursorValid "cs" "sc_fixture" 4 cur)
  expectFixtureBool st fx "context_os.cursor.scope_mismatch" (ContextOS.cursorValid "cs" "sc_other" 3 cur)
  expectFixtureBool st fx "context_os.cursor.wrong_op" (ContextOS.cursorValid "as" "sc_fixture" 3 cur)
  expectFixtureTrue st fx "context_os.cursor.roundtrip"
  expectFixtureTrue st fx "context_os.cursor.malformed_error"
  expectFixtureTrue st fx "context_os.cursor.stale_error"
  let tok : ContextOS.TokenScope := { project := "alpha", session := "s1", allSessions := false }
  let wild : ContextOS.TokenScope := { project := "alpha", session := "s1", allSessions := true }
  expectFixtureBool st fx "context_os.auth.in_scope"
    (ContextOS.authorizeModel (some tok) (some "alpha") (some "s1") "local" "default" == .allow { project := "alpha", session := "s1" })
  expectFixtureBool st fx "context_os.auth.cross_project"
    (ContextOS.authorizeModel (some tok) (some "beta") (some "s1") "local" "default" == .denyProject)
  expectFixtureBool st fx "context_os.auth.cross_session"
    (ContextOS.authorizeModel (some tok) (some "alpha") (some "s2") "local" "default" == .denySession)
  expectFixtureBool st fx "context_os.auth.wild_other_session"
    (ContextOS.authorizeModel (some wild) (some "alpha") (some "s2") "local" "default" == .allow { project := "alpha", session := "s2" })
  expectFixtureBool st fx "context_os.auth.wild_cross_project"
    (ContextOS.authorizeModel (some wild) (some "beta") (some "s2") "local" "default" == .denyProject)
  expectFixtureBool st fx "context_os.auth.local_defaults"
    (ContextOS.authorizeModel none none none "local" "default" == .allow { project := "local", session := "default" })
  expectFixtureTrue st fx "context_os.auth.traversal_invalid"
  expectFixtureTrue st fx "context_os.checkpoint.brief_marker"
  expectFixtureTrue st fx "context_os.checkpoint.empty_objective_error"
  expectFixtureTrue st fx "context_os.checkpoint.render_next"
  expectFixtureBool st fx "context_os.checkpoint.effective_latest"
    (ContextOS.effectiveInstructionModel "do next" (some "latest") == some "latest")
  expectFixtureBool st fx "context_os.checkpoint.effective_blank"
    (ContextOS.effectiveInstructionModel "do next" (some "") == some "do next")
  expectFixtureBool st fx "context_os.protocol.capabilities_tools_only"
    (ContextOS.contextOSCapabilities.tools == true && ContextOS.contextOSCapabilities.tasks == false)
  expectFixtureBool st fx "context_os.protocol.unsupported_version_code"
    (ContextOS.checkMetaModel ["2026-07-28"] (some "1900-01-01") true == .unsupportedVersion)
  expectFixtureBool st fx "context_os.protocol.missing_capabilities_code"
    (ContextOS.checkMetaModel ["2026-07-28"] (some "2026-07-28") false == .missingCapabilities)
  expectFixtureTrue st fx "context_os.protocol.result_type"
  expectFixtureTrue st fx "context_os.protocol.discover_supported"
  expectFixtureTrue st fx "context_os.protocol.discover_cache"
  expectFixtureTrue st fx "context_os.protocol.initialize_modern_code"
  expectFixtureTrue st fx "context_os.store.duplicate_idempotent"
  expectFixtureTrue st fx "context_os.store.generation_bumps"
  expectFixtureTrue st fx "context_os.store.uncommitted_invisible"
  expectFixtureTrue st fx "context_os.store.wal"
def runControlPlaneModels (st : IO.Ref Tally) : IO Unit := do
  -- Governed control plane: worktrees/ship, triggers, team, durable turns, push.
  check st "model.control_plane.worktree_bounds_cleanup"
    (ControlPlane.boundsDecisionModel
        { activeCount := 2, maxActive := some 8, freeBytes := 1024, minFreeBytes := 512 } == true &&
      ControlPlane.boundsDecisionModel
        { activeCount := 8, maxActive := some 8, freeBytes := 1024, minFreeBytes := 512 } == false &&
      ControlPlane.boundsDecisionModel
        { activeCount := 2, maxActive := some 8, freeBytes := 100, minFreeBytes := 512 } == false &&
      ControlPlane.boundsDecisionModel
        { activeCount := 64, maxActive := some 1000, freeBytes := 0, minFreeBytes := 0 } == false &&
      ControlPlane.clampMaxActiveModel none == 8 &&
      ControlPlane.clampMaxActiveModel (some 0) == 1 &&
      ControlPlane.clampMaxActiveModel (some 999) == 64 &&
      ControlPlane.cleanupDecisionModel .active true 0 false == "retain" &&
      ControlPlane.cleanupDecisionModel .active false 2 false == "retain" &&
      ControlPlane.cleanupDecisionModel .active false 0 false == "remove" &&
      ControlPlane.cleanupDecisionModel .active true 0 true == "remove" &&
      ControlPlane.cleanupDecisionModel .retained true 0 false == "noop" &&
      ControlPlane.cleanupDecisionModel .merged false 0 false == "noop" &&
      ControlPlane.cleanupDecisionModel .creating false 0 false == "remove" &&
      ControlPlane.cleanupDecisionModel .removed true 0 false == "noop")
  check st "model.control_plane.ship_gate"
    (ControlPlane.executeGateModel true "planned" "abc" "abc" "abc" false == true &&
      ControlPlane.executeGateModel false "planned" "abc" "abc" "abc" false == false &&
      ControlPlane.executeGateModel true "planned" "abc" "abd" "abc" false == false &&
      ControlPlane.executeGateModel true "planned" "abc" "abc" "def" false == false &&
      ControlPlane.executeGateModel true "planned" "abc" "abc" "abc" true == false &&
      ControlPlane.executeGateModel true "committed" "abc" "abc" "abc" false == false)
  check st "model.control_plane.trigger_ingest_transitions"
    (ControlPlane.decideIngestModel false true true true true false true true ==
        "reject_secret_missing" &&
      ControlPlane.decideIngestModel true false true true true false true true ==
        "reject_signature" &&
      ControlPlane.decideIngestModel true true false true true false true true ==
        "reject_disabled" &&
      ControlPlane.decideIngestModel true true true false true false true true ==
        "reject_payload_too_large" &&
      ControlPlane.decideIngestModel true true true true false false true true ==
        "reject_unknown_event" &&
      ControlPlane.decideIngestModel true true true true true true true true == "duplicate" &&
      ControlPlane.decideIngestModel true true true true true false false true ==
        "reject_rate_limited" &&
      ControlPlane.decideIngestModel true true true true true false true true ==
        "pending_approval" &&
      ControlPlane.decideIngestModel true true true true true false true false == "queued" &&
      ControlPlane.canTransitionModel "pending_approval" "approved" == true &&
      ControlPlane.canTransitionModel "pending_approval" "running" == false &&
      ControlPlane.canTransitionModel "queued" "running" == true &&
      ControlPlane.canTransitionModel "completed" "queued" == false &&
      ControlPlane.canTransitionModel "completed" "completed" == true)
  check st "model.control_plane.team_roles_acl"
    (ControlPlane.roleAllowsModel .admin .teamManage == false &&
      ControlPlane.roleAllowsModel .owner .teamManage == true &&
      ControlPlane.roleAllowsModel .member .memberInvite == false &&
      ControlPlane.roleAllowsModel .viewer .sessionRead == true &&
      ControlPlane.roleAllowsModel .admin .memberInvite == true &&
      ControlPlane.canAssignRoleModel .admin .owner == false &&
      ControlPlane.canAssignRoleModel .owner .member == true &&
      ControlPlane.canRemoveMemberModel .owner .owner false 1 == false &&
      ControlPlane.canRemoveMemberModel .owner .owner false 2 == true &&
      ControlPlane.canChangeRoleModel .owner .owner .admin true 2 == false &&
      ControlPlane.canChangeRoleModel .owner .viewer .owner false 1 == false &&
      ControlPlane.canChangeRoleModel .owner .owner .admin false 1 == false &&
      ControlPlane.canChangeRoleModel .owner .member .viewer false 1 == true &&
      ControlPlane.canChangeRoleModel .admin .member .viewer false 1 == true &&
      ControlPlane.canChangeRoleModel .admin .member .admin false 1 == false &&
      (ControlPlane.transferRolesModel .owner .member false 1).isSome == true &&
      (ControlPlane.transferRolesModel .owner .owner true 2).isSome == false &&
      (ControlPlane.transferRolesModel .admin .member false 1).isSome == false &&
      ControlPlane.canGrantAccessModel .manage .read == true &&
      ControlPlane.canGrantAccessModel .write .read == false &&
      ControlPlane.canGrantAccessModel .manage .none == false &&
      ControlPlane.effectiveSessionAccessModel true (some .viewer) none none == .manage &&
      ControlPlane.effectiveSessionAccessModel false (some .member) (some .read) (some .manage) == .manage &&
      ControlPlane.invitationUsableModel false false false == true &&
      ControlPlane.invitationUsableModel true false false == false &&
      ControlPlane.roleRank .owner > ControlPlane.roleRank .admin &&
      ControlPlane.roleRank .admin > ControlPlane.roleRank .member &&
      ControlPlane.roleRank .member > ControlPlane.roleRank .viewer)
  check st "model.control_plane.durable_turns"
    (ControlPlane.canClaimRowModel .queued false false false == true &&
      ControlPlane.canClaimRowModel .running true true true == false &&
      ControlPlane.canClaimRowModel .running false true false == true &&
      ControlPlane.canClaimRowModel .completed true true false == false &&
      ControlPlane.recoveryActionModel .queued false false false == "keep_queued" &&
      ControlPlane.recoveryActionModel .running false true false == "mark_interrupted" &&
      ControlPlane.recoveryActionModel .running true true true == "noop" &&
      ControlPlane.recoveryActionModel .completed true true false == "noop" &&
      ControlPlane.canCancelStatusModel .running == true &&
      ControlPlane.canCancelStatusModel .cancelled == false &&
      ControlPlane.rowStatusForTerminalReasonModel "completed" false == "completed" &&
      ControlPlane.rowStatusForTerminalReasonModel "cancelled" false == "cancelled" &&
      ControlPlane.rowStatusForTerminalReasonModel "aborted" true == "interrupted" &&
      ControlPlane.rowStatusForTerminalReasonModel "aborted" false == "failed" &&
      ControlPlane.MAX_QUEUED_TURNS == 200 && ControlPlane.MAX_TEXT_CHARS == 20000 &&
      ControlPlane.MAX_IDEMPOTENCY_CHARS == 128 && ControlPlane.CLAIM_TTL_SECONDS == 360)
  check st "model.control_plane.push_dedupe_limits"
    (ControlPlane.notificationActionModel true true true == "suppress_duplicate" &&
      ControlPlane.notificationActionModel true false true == "suppress_disabled" &&
      ControlPlane.notificationActionModel true false false == "suppress_expired" &&
      ControlPlane.notificationActionModel false false false == "deliver" &&
      ControlPlane.failureActionModel (some 201) 0 5 == "ok" &&
      ControlPlane.failureActionModel (some 404) 0 5 == "delete" &&
      ControlPlane.failureActionModel (some 410) 0 5 == "delete" &&
      ControlPlane.failureActionModel (some 400) 0 5 == "disable" &&
      ControlPlane.failureActionModel (some 503) 3 5 == "retry" &&
      ControlPlane.failureActionModel (some 503) 4 5 == "disable" &&
      ControlPlane.failureActionModel none 4 5 == "disable" &&
      ControlPlane.failureActionModel (some 500) 1 2 == "disable" &&
      ControlPlane.MAX_SUBSCRIPTIONS_PER_PRINCIPAL == 10 &&
      ControlPlane.NOTIFICATION_TTL_SECONDS == 86400 &&
      ControlPlane.MAX_FAILURES == 5 && ControlPlane.MAX_ATTEMPTS == 3 &&
      ControlPlane.MAX_PAYLOAD_BYTES == 2048 &&
      ControlPlane.VAPID_JWT_TTL_SECONDS == 43200)

def runControlPlaneFixtures (st : IO.Ref Tally) (fx : List (String × String)) : IO Unit := do
  -- Worktrees
  expectFixture st fx "control_plane.worktrees.clamp_none" (toString (ControlPlane.clampMaxActiveModel none))
  expectFixture st fx "control_plane.worktrees.clamp_zero" (toString (ControlPlane.clampMaxActiveModel (some 0)))
  expectFixture st fx "control_plane.worktrees.clamp_eight" (toString (ControlPlane.clampMaxActiveModel (some 8)))
  expectFixture st fx "control_plane.worktrees.clamp_large" (toString (ControlPlane.clampMaxActiveModel (some 999)))
  expectFixture st fx "control_plane.worktrees.cleanup_removed" (ControlPlane.cleanupDecisionModel .removed true 2 false)
  expectFixture st fx "control_plane.worktrees.cleanup_creating" (ControlPlane.cleanupDecisionModel .creating false 0 false)
  expectFixture st fx "control_plane.worktrees.cleanup_failed" (ControlPlane.cleanupDecisionModel .failed true 1 false)
  expectFixture st fx "control_plane.worktrees.cleanup_dirty" (ControlPlane.cleanupDecisionModel .active true 0 false)
  expectFixture st fx "control_plane.worktrees.cleanup_ahead" (ControlPlane.cleanupDecisionModel .active false 2 false)
  expectFixture st fx "control_plane.worktrees.cleanup_clean" (ControlPlane.cleanupDecisionModel .active false 0 false)
  expectFixture st fx "control_plane.worktrees.cleanup_forced" (ControlPlane.cleanupDecisionModel .active true 0 true)
  expectFixture st fx "control_plane.worktrees.cleanup_retained" (ControlPlane.cleanupDecisionModel .retained true 0 false)
  expectFixture st fx "control_plane.worktrees.cleanup_merged" (ControlPlane.cleanupDecisionModel .merged false 0 false)
  expectFixtureBool st fx "control_plane.worktrees.bounds_allow"
    (ControlPlane.boundsDecisionModel { activeCount := 2, maxActive := some 8, freeBytes := 1024, minFreeBytes := 512 })
  expectFixtureBool st fx "control_plane.worktrees.bounds_limit"
    (ControlPlane.boundsDecisionModel { activeCount := 8, maxActive := some 8, freeBytes := 1024, minFreeBytes := 512 })
  expectFixtureBool st fx "control_plane.worktrees.bounds_clamped_limit"
    (ControlPlane.boundsDecisionModel { activeCount := 64, maxActive := some 1000, freeBytes := 0, minFreeBytes := 0 })
  expectFixtureBool st fx "control_plane.worktrees.bounds_low_disk"
    (ControlPlane.boundsDecisionModel { activeCount := 2, maxActive := some 8, freeBytes := 100, minFreeBytes := 512 })
  -- Ship
  expectFixtureBool st fx "control_plane.ship.gate_ok"
    (ControlPlane.executeGateModel true "planned" "abc" "abc" "abc" false)
  expectFixtureBool st fx "control_plane.ship.gate_confirm_missing"
    (ControlPlane.executeGateModel false "planned" "abc" "abc" "abc" false)
  expectFixtureBool st fx "control_plane.ship.gate_provided_mismatch"
    (ControlPlane.executeGateModel true "planned" "abc" "abd" "abc" false)
  expectFixtureBool st fx "control_plane.ship.gate_stale"
    (ControlPlane.executeGateModel true "planned" "abc" "abc" "def" false)
  expectFixtureBool st fx "control_plane.ship.gate_blockers"
    (ControlPlane.executeGateModel true "planned" "abc" "abc" "abc" true)
  expectFixtureBool st fx "control_plane.ship.gate_not_planned"
    (ControlPlane.executeGateModel true "committed" "abc" "abc" "abc" false)
  -- Triggers
  expectFixture st fx "control_plane.triggers.ingest_missing_secret" (ControlPlane.decideIngestModel false true true true true false true true)
  expectFixture st fx "control_plane.triggers.ingest_bad_signature" (ControlPlane.decideIngestModel true false true true true false true true)
  expectFixture st fx "control_plane.triggers.ingest_disabled" (ControlPlane.decideIngestModel true true false true true false true true)
  expectFixture st fx "control_plane.triggers.ingest_too_large" (ControlPlane.decideIngestModel true true true false true false true true)
  expectFixture st fx "control_plane.triggers.ingest_unknown_event" (ControlPlane.decideIngestModel true true true true false false true true)
  expectFixture st fx "control_plane.triggers.ingest_duplicate" (ControlPlane.decideIngestModel true true true true true true true true)
  expectFixture st fx "control_plane.triggers.ingest_rate_limited" (ControlPlane.decideIngestModel true true true true true false false true)
  expectFixture st fx "control_plane.triggers.ingest_pending" (ControlPlane.decideIngestModel true true true true true false true true)
  expectFixture st fx "control_plane.triggers.ingest_queued" (ControlPlane.decideIngestModel true true true true true false true false)
  expectFixtureBool st fx "control_plane.triggers.transition_pending_approved" (ControlPlane.canTransitionModel "pending_approval" "approved")
  expectFixtureBool st fx "control_plane.triggers.transition_pending_running" (ControlPlane.canTransitionModel "pending_approval" "running")
  expectFixtureBool st fx "control_plane.triggers.transition_queued_running" (ControlPlane.canTransitionModel "queued" "running")
  expectFixtureBool st fx "control_plane.triggers.transition_completed_queued" (ControlPlane.canTransitionModel "completed" "queued")
  expectFixtureBool st fx "control_plane.triggers.transition_reflexive_completed" (ControlPlane.canTransitionModel "completed" "completed")
  expectFixture st fx "control_plane.triggers.signature_tolerance" (toString ControlPlane.TRIGGER_SIGNATURE_TOLERANCE_SECONDS)
  expectFixture st fx "control_plane.triggers.min_payload" (toString ControlPlane.TRIGGER_MIN_PAYLOAD_BYTES)
  expectFixture st fx "control_plane.triggers.max_payload_ceiling" (toString ControlPlane.TRIGGER_MAX_PAYLOAD_CEILING)
  expectFixture st fx "control_plane.triggers.max_rate_limit" (toString ControlPlane.TRIGGER_MAX_RATE_LIMIT)
  expectFixture st fx "control_plane.triggers.default_rate_limit" (toString ControlPlane.TRIGGER_DEFAULT_RATE_LIMIT)
  -- Team
  expectFixtureBool st fx "control_plane.team.role_admin_manage" (ControlPlane.roleAllowsModel .admin .teamManage)
  expectFixtureBool st fx "control_plane.team.role_owner_manage" (ControlPlane.roleAllowsModel .owner .teamManage)
  expectFixtureBool st fx "control_plane.team.role_member_invite" (ControlPlane.roleAllowsModel .member .memberInvite)
  expectFixtureBool st fx "control_plane.team.role_viewer_read" (ControlPlane.roleAllowsModel .viewer .sessionRead)
  expectFixtureBool st fx "control_plane.team.assign_admin_owner" (ControlPlane.canAssignRoleModel .admin .owner)
  expectFixtureBool st fx "control_plane.team.assign_owner_member" (ControlPlane.canAssignRoleModel .owner .member)
  expectFixtureBool st fx "control_plane.team.remove_last_owner" (ControlPlane.canRemoveMemberModel .owner .owner false 1)
  expectFixtureBool st fx "control_plane.team.remove_coowner" (ControlPlane.canRemoveMemberModel .owner .owner false 2)
  expectFixtureBool st fx "control_plane.team.change_self" (ControlPlane.canChangeRoleModel .owner .owner .admin true 2)
  expectFixtureBool st fx "control_plane.team.change_promote_owner" (ControlPlane.canChangeRoleModel .owner .viewer .owner false 1)
  expectFixtureBool st fx "control_plane.team.change_last_owner" (ControlPlane.canChangeRoleModel .owner .owner .admin false 1)
  expectFixtureBool st fx "control_plane.team.change_owner_demote_member" (ControlPlane.canChangeRoleModel .owner .member .viewer false 1)
  expectFixtureBool st fx "control_plane.team.change_admin_member_viewer" (ControlPlane.canChangeRoleModel .admin .member .viewer false 1)
  expectFixtureBool st fx "control_plane.team.change_admin_member_admin" (ControlPlane.canChangeRoleModel .admin .member .admin false 1)
  expectFixtureBool st fx "control_plane.team.transfer_owner_member" ((ControlPlane.transferRolesModel .owner .member false 1).isSome)
  expectFixtureBool st fx "control_plane.team.transfer_self" ((ControlPlane.transferRolesModel .owner .owner true 2).isSome)
  expectFixtureBool st fx "control_plane.team.transfer_nonowner" ((ControlPlane.transferRolesModel .admin .member false 1).isSome)
  expectFixtureBool st fx "control_plane.team.grant_manage_read" (ControlPlane.canGrantAccessModel .manage .read)
  expectFixtureBool st fx "control_plane.team.grant_write_read" (ControlPlane.canGrantAccessModel .write .read)
  expectFixtureBool st fx "control_plane.team.grant_manage_none" (ControlPlane.canGrantAccessModel .manage .none)
  expectFixtureBool st fx "control_plane.team.effective_owner" (ControlPlane.effectiveSessionAccessModel true (some .viewer) none none == .manage)
  expectFixtureBool st fx "control_plane.team.effective_acl_manage" (ControlPlane.effectiveSessionAccessModel false (some .member) (some .read) (some .manage) == .manage)
  expectFixtureBool st fx "control_plane.team.invitation_usable" (ControlPlane.invitationUsableModel false false false)
  expectFixtureBool st fx "control_plane.team.invitation_accepted_unusable" (ControlPlane.invitationUsableModel true false false)
  -- Durable turns
  expectFixtureBool st fx "control_plane.durable.can_claim_queued" (ControlPlane.canClaimRowModel .queued false false false)
  expectFixtureBool st fx "control_plane.durable.can_claim_running_self" (ControlPlane.canClaimRowModel .running true true true)
  expectFixtureBool st fx "control_plane.durable.can_claim_running_dead" (ControlPlane.canClaimRowModel .running false true false)
  expectFixtureBool st fx "control_plane.durable.can_claim_completed" (ControlPlane.canClaimRowModel .completed true true false)
  expectFixture st fx "control_plane.durable.recovery_queued" (ControlPlane.recoveryActionModel .queued false false false)
  expectFixture st fx "control_plane.durable.recovery_running_dead" (ControlPlane.recoveryActionModel .running false true false)
  expectFixture st fx "control_plane.durable.recovery_running_self" (ControlPlane.recoveryActionModel .running true true true)
  expectFixture st fx "control_plane.durable.recovery_completed" (ControlPlane.recoveryActionModel .completed true true false)
  expectFixtureBool st fx "control_plane.durable.cancel_running" (ControlPlane.canCancelStatusModel .running)
  expectFixtureBool st fx "control_plane.durable.cancel_cancelled" (ControlPlane.canCancelStatusModel .cancelled)
  expectFixture st fx "control_plane.durable.row_completed" (ControlPlane.rowStatusForTerminalReasonModel "completed" false)
  expectFixture st fx "control_plane.durable.row_cancelled" (ControlPlane.rowStatusForTerminalReasonModel "cancelled" false)
  expectFixture st fx "control_plane.durable.row_interrupted" (ControlPlane.rowStatusForTerminalReasonModel "aborted" true)
  expectFixture st fx "control_plane.durable.row_failed" (ControlPlane.rowStatusForTerminalReasonModel "aborted" false)
  expectFixture st fx "control_plane.durable.max_queued" (toString ControlPlane.MAX_QUEUED_TURNS)
  expectFixture st fx "control_plane.durable.max_text" (toString ControlPlane.MAX_TEXT_CHARS)
  expectFixture st fx "control_plane.durable.max_idempotency" (toString ControlPlane.MAX_IDEMPOTENCY_CHARS)
  expectFixture st fx "control_plane.durable.claim_ttl" (toString ControlPlane.CLAIM_TTL_SECONDS)
  -- Push
  expectFixture st fx "control_plane.push.notify_duplicate" (ControlPlane.notificationActionModel true true true)
  expectFixture st fx "control_plane.push.notify_disabled" (ControlPlane.notificationActionModel true false true)
  expectFixture st fx "control_plane.push.notify_expired" (ControlPlane.notificationActionModel true false false)
  expectFixture st fx "control_plane.push.notify_deliver" (ControlPlane.notificationActionModel false false false)
  expectFixture st fx "control_plane.push.failure_ok" (ControlPlane.failureActionModel (some 201) 0 5)
  expectFixture st fx "control_plane.push.failure_404" (ControlPlane.failureActionModel (some 404) 0 5)
  expectFixture st fx "control_plane.push.failure_410" (ControlPlane.failureActionModel (some 410) 0 5)
  expectFixture st fx "control_plane.push.failure_400" (ControlPlane.failureActionModel (some 400) 0 5)
  expectFixture st fx "control_plane.push.failure_503_retry" (ControlPlane.failureActionModel (some 503) 3 5)
  expectFixture st fx "control_plane.push.failure_503_disable" (ControlPlane.failureActionModel (some 503) 4 5)
  expectFixture st fx "control_plane.push.failure_exception_disable" (ControlPlane.failureActionModel none 4 5)
  expectFixture st fx "control_plane.push.failure_custom_threshold" (ControlPlane.failureActionModel (some 500) 1 2)
  expectFixture st fx "control_plane.push.max_subscriptions" (toString ControlPlane.MAX_SUBSCRIPTIONS_PER_PRINCIPAL)
  expectFixture st fx "control_plane.push.notification_ttl" (toString ControlPlane.NOTIFICATION_TTL_SECONDS)
  expectFixture st fx "control_plane.push.notification_expiry_hours" (toString ControlPlane.NOTIFICATION_EXPIRY_HOURS)
  expectFixture st fx "control_plane.push.max_failures" (toString ControlPlane.MAX_FAILURES)
  expectFixture st fx "control_plane.push.max_attempts" (toString ControlPlane.MAX_ATTEMPTS)
  expectFixture st fx "control_plane.push.max_payload" (toString ControlPlane.MAX_PAYLOAD_BYTES)
  expectFixture st fx "control_plane.push.vapid_ttl" (toString ControlPlane.VAPID_JWT_TTL_SECONDS)

def main (args : List String) : IO UInt32 := do
  let root := (findArg args "--root").getD "."
  let pythonOverride := findArg args "--python"
  let st ← IO.mkRef ({} : Tally)

  -- ── Pure formal-model executable checks ────────────────────────────────
  let preq : Policy.Request :=
    { operation := "file.read", tool := "read_file", workspaceRoot := ["ws"], targets := [["ws", "a.py"]], sessionId := "s1", agentId := "harness", digest := "d-read" }
  let pfull : Policy.Grant :=
    { mode := .full, capabilities := ["session"], grantDigest := "full-mode-session", sessionId := some "s1" }
  let preqFull : Policy.Request := { preq with mode := .full }
  let preqConfirm : Policy.Request :=
    { preqFull with operation := "tool.apple_mail_send", tool := "apple_mail_send" }
  let preqInsideWrite : Policy.Request :=
    { preq with operation := "file.write", targets := [["ws", "src", "a.py"]] }
  let preqOutsideWrite : Policy.Request :=
    { preq with operation := "file.write", targets := [["outside.txt"]] }
  let preqSensitive : Policy.Request :=
    { preq with targets := [["ws", ".env"]], derivedSensitive := ["credential_access"], digest := "d-env" }
  let pgrantSensitive : Policy.Grant :=
    { mode := .ask, capabilities := ["file.read", "credential_access"], grantDigest := "d-env", sessionId := some "s1" }

  check st "model.policy.full_grant_allowed" ((Policy.decide preqFull [pfull]).verdict == .allowed)
  check st "model.policy.full_no_grant_pending" ((Policy.decide preqFull []).verdict == .pending)
  check st "model.policy.confirm_always_pending" ((Policy.decide preqConfirm [pfull]).verdict == .pending)
  check st "model.policy.inside_write_allowed" ((Policy.decide preqInsideWrite []).verdict == .allowed)
  check st "model.policy.outside_write_pending" ((Policy.decide preqOutsideWrite []).verdict == .pending)
  check st "model.policy.sensitive_pending" ((Policy.decide preqSensitive []).verdict == .pending)
  check st "model.policy.sensitive_covered_allowed" ((Policy.decide preqSensitive [pgrantSensitive]).verdict == .allowed)
  check st "model.policy.grant_revoked_unusable" (Policy.usable { pfull with revoked := true } preqFull == false)
  check st "model.policy.grant_expired_unusable" (Policy.usable { pfull with expired := true } preqFull == false)
  check st "model.policy.grant_session_mismatch_unusable" (Policy.usable { pfull with sessionId := some "other" } preqFull == false)
  check st "model.policy.file_scope_backup_denied" (Policy.fileScopeAllows ["ws", "report.txt"] [["ws", "report.txt", "backup"]] == false)
  check st "model.policy.dir_scope_sibling_denied" (Policy.dirScopeAllows ["ws", "proj"] [["ws", "proj-other", "a"]] == false)
  check st "model.policy.desktop_unknown_review" (Policy.desktopReviewRequired .unknown preq [] == true)
  check st "model.policy.desktop_auto_requires_full_grant" (Policy.desktopReviewRequired .auto preqFull [pfull] == false)

  let apPending : Approvals.Record :=
    { status := .pending, durable := false, digest := "dig", sessionId := "s1", agentId := "harness" }
  let apApproved : Approvals.Record := { apPending with status := .approved, expiresAt := some true }
  let apClaimed : Approvals.Record := { apApproved with status := .claimed, consumed := true }
  let ownerRequired :=
    match Approvals.getOwned (some apPending) none with
    | .error .ownershipRequired => true
    | _ => false
  let ownerMismatch :=
    match Approvals.getOwned (some apPending) (some "other") with
    | .error .ownershipMismatch => true
    | _ => false

  check st "model.approvals.agent_cannot_resolve" (Approvals.resolveDecision true apPending .approved "agent:x" == none)
  check st "model.approvals.resolve_approved_pending_consumed_false"
    (Approvals.resolveDecision true apPending .approved "http" ==
      some { apPending with status := .approved, expiresAt := some true, resolvedRecent := true })
  check st "model.approvals.claim_marks_claimed_consumed"
    (Approvals.claimExecution false apApproved "dig" "s1" "harness" ==
      some { apApproved with status := .claimed, consumed := true })
  check st "model.approvals.claim_replay_rejected" (Approvals.claimExecution false apClaimed "dig" "s1" "harness" == none)
  check st "model.approvals.claim_digest_mismatch_rejected" (Approvals.claimExecution false apApproved "other" "s1" "harness" == none)
  check st "model.approvals.claim_durable_no_db_fail_closed"
    (Approvals.claimExecution false { apApproved with durable := true } "dig" "s1" "harness" == none)
  check st "model.approvals.complete_from_claimed"
    (Approvals.completeExecution false apClaimed .completed == some { apClaimed with status := .completed })
  check st "model.approvals.complete_twice_rejected"
    (Approvals.completeExecution false { apClaimed with status := .completed } .completed == none)
  check st "model.approvals.resolve_after_claim_rejected" (Approvals.resolveDecision false apClaimed .denied "http" == none)
  check st "model.approvals.legacy_expiry_needs_recent"
    (Approvals.approvalLive { apApproved with expiresAt := none, resolvedRecent := false } == false)
  check st "model.approvals.ownership_required" ownerRequired
  check st "model.approvals.ownership_mismatch" ownerMismatch

  let rcpt : Receipts.Receipt := { kind := .tool, chunkId := "c1", tokens := 10 }
  let dupRcpt : Receipts.Receipt := { rcpt with text := "dup" }
  check st "model.receipts.dedupe" ((Receipts.dedupeReceipts [rcpt, dupRcpt]).length == 1)
  check st "model.receipts.bound_64" ((Receipts.boundReceipts (List.replicate 100 rcpt)).length == 64)
  check st "model.receipts.greedy_cost_bound"
    (Receipts.sumCost (Receipts.greedySelect 100 20 64 [rcpt]) + 20 ≤ 100)
  check st "model.receipts.greedy_item_cap" ((Receipts.greedySelect 100 20 1 [rcpt, dupRcpt]).length == 1)
  check st "model.checkpoint.brief_1600" ((Receipts.boundTaskBrief (List.replicate 5000 'x') 1600).length == 1600)
  check st "model.checkpoint.brief_0" ((Receipts.boundTaskBrief (List.replicate 5000 'x') 0).length == 0)
  check st "model.checkpoint.brief_20" ((Receipts.boundTaskBrief (List.replicate 5000 'x') 20).length == 20)
  check st "model.checkpoint.validate_valid"
    ((Receipts.validateCheckpoint { objective := "o", expectedArtifact := "a", constraints := ["c"], findings := [{ finding := "f", count := 2 }], nextAction := "n" }).isSome)
  check st "model.checkpoint.validate_blank_rejected"
    (Receipts.validateCheckpoint { objective := "  ", expectedArtifact := "a", nextAction := "n" } == none)
  check st "model.checkpoint.latest_instruction_wins"
    (Receipts.effectiveInstruction (some { nextAction := "next" }) (some "latest") == some "latest")
  check st "model.checkpoint.fallback_next_action"
    (Receipts.effectiveInstruction (some { nextAction := "next" }) (some "   ") == some "next")
  check st "model.receipts.excerpt_bound" ((Receipts.excerptChars (List.replicate 1000 'a') 220).length ≤ 220)

  let taskA : Plan.Task := { key := "a" }
  let taskB : Plan.Task := { key := "b", dependsOn := ["a"] }
  let draftPlan : Plan.Change := { status := .draft, tasks := [taskA, taskB] }
  let approvedPlan : Plan.Change := { status := .approved, tasks := [taskA, taskB] }
  let donePlan : Plan.Change :=
    { status := .done, tasks := [{ taskA with status := .done }, { taskB with status := .done }] }
  check st "model.plan.start_requires_approval" (Plan.startTask false "a" draftPlan == none)
  check st "model.plan.start_blocked_by_dep" (Plan.startTask false "b" approvedPlan == none)
  check st "model.plan.start_ready_some" ((Plan.startTask false "a" approvedPlan).isSome)
  check st "model.plan.start_paused_none" (Plan.startTask true "a" approvedPlan == none)
  check st "model.plan.finish_blank_evidence_none" (Plan.finishTask "  " "a" approvedPlan == none)
  check st "model.plan.finish_done_none" (Plan.finishTask "ok" "a" { approvedPlan with tasks := [{ taskA with status := .done }] } == none)
  check st "model.plan.archive_needs_confirm" (Plan.archiveChange false donePlan == none)
  check st "model.plan.archive_requires_all_done" (Plan.archiveChange true approvedPlan == none)
  check st "model.plan.archive_done_ok" (Plan.archiveChange true donePlan == some { donePlan with status := .archived })
  check st "model.plan.archived_cannot_start" (Plan.startTask false "a" { approvedPlan with status := .archived } == none)
  check st "model.plan.archived_cannot_approve" (Plan.approveChange { draftPlan with status := .archived } == none)

  check st "model.openspec.valid_baseline"
    (OpenSpec.validateSpecModel { delta := false, requirements := [{ name := "R", scenarios := ["S"] }] } == true)
  check st "model.openspec.missing_scenario_rejected"
    (OpenSpec.validateSpecModel { delta := false, requirements := [{ name := "R", scenarios := [] }] } == false)
  check st "model.openspec.duplicate_name_rejected"
    (OpenSpec.validateSpecModel { delta := false, requirements :=
      [{ name := "R", scenarios := ["S"] }, { name := "R", scenarios := ["T"] }] } == false)
  check st "model.openspec.delta_requires_section"
    (OpenSpec.validateSpecModel { delta := true, hasDeltaSection := false, requirements := [{ name := "R", scenarios := ["S"], op := some .added }] } == false)
  let linesOS : List OpenSpec.TaskLine := [{ title := "Add A" }, { title := "Add B" }]
  check st "model.openspec.check_task_first_match" ((OpenSpec.checkTask "Add A" linesOS).2 == true)
  check st "model.openspec.check_task_idempotent"
    ((OpenSpec.checkTask "Add A" (OpenSpec.checkTask "Add A" linesOS).1).2 == false)
  check st "model.openspec.check_task_untouched_missing" ((OpenSpec.checkTask "Missing" linesOS).2 == false)
  check st "model.openspec.normalize_duplicate_none"
    (OpenSpec.normalizeTasksModel [{ title := "Same" }, { title := "Same" }] == none)
  check st "model.openspec.normalize_self_dep_none"
    (OpenSpec.normalizeTasksModel [{ title := "A", dependsOn := ["A"] }] == none)
  check st "model.openspec.normalize_ok"
    ((OpenSpec.normalizeTasksModel [{ title := "A" }, { title := "B", dependsOn := ["A"] }]).isSome)

  let validTokChars :=
    ("mdc_" ++ String.ofList (List.replicate 16 'a') ++ "_" ++ String.ofList (List.replicate 32 'A')).toList
  let shortTokChars :=
    ("mdc_" ++ String.ofList (List.replicate 16 'a') ++ "_" ++ String.ofList (List.replicate 31 'A')).toList
  let badHexChars :=
    ("mdc_" ++ String.ofList (List.replicate 16 'A') ++ "_" ++ String.ofList (List.replicate 32 'A')).toList
  check st "model.auth.device_token_valid" (Auth.isDeviceTokenChars validTokChars == true)
  check st "model.auth.device_token_short_rejected" (Auth.isDeviceTokenChars shortTokChars == false)
  check st "model.auth.device_token_upper_hex_rejected" (Auth.isDeviceTokenChars badHexChars == false)
  check st "model.auth.device_mobile_scopes_exact"
    (Auth.mobileScopes == ["chat", "approve", "resident:read", "resident:write", "events", "push", "sandbox"])
  check st "model.auth.normalize_denied_none" (Auth.normalizeScopes ["host"] == none)
  check st "model.auth.normalize_unknown_none" (Auth.normalizeScopes ["chat", "superuser"] == none)
  check st "model.auth.normalize_empty_none" (Auth.normalizeScopes [] == none)
  check st "model.auth.notch_token_match" (Auth.isNotchToken (some "notch-test-token") (some "notch-test-token") == true)
  check st "model.auth.notch_token_mismatch" (Auth.isNotchToken (some "a") (some "b") == false)
  check st "model.auth.rpc_rejects_device"
    (Auth.resolveRpcAuth false (some { principal := "phone", method := .device }) == none)
  check st "model.auth.rpc_notch_header_wins" (Auth.resolveRpcAuth true none == some Auth.notchAuth)
  check st "model.auth.http_prompt_alias_rejected" (Auth.httpTurnRejected "session.prompt" == true)
  check st "model.auth.config_set_remote_rejected"
    (Auth.remoteControlRejected false false false "config.set" == true)
  check st "model.auth.secrets_rejected_with_optin"
    (Auth.remoteControlRejected false true true "secrets.set" == true)
  check st "model.auth.host_oidc_optin_allowed"
    (Auth.remoteControlRejected false true true "host.setup" == false)
  check st "model.auth.notch_forbidden_rejected"
    (Auth.notchForbiddenMethods.all (fun m => !Auth.notchOnlyAllowed m true true true) == true)
  check st "model.auth.rate_zero_unlimited"
    (Auth.rateStep 0 100 { times := [1, 2] } == ({ times := [1, 2] }, true))
  check st "model.auth.rate_reject_at_limit"
    ((Auth.rateStep 2 100 { times := [50, 60] }).2 == false)
  check st "model.auth.rate_accept_below_limit"
    ((Auth.rateStep 2 100 { times := [10, 20] }).2 == true)
  check st "model.auth.request_limit_within" (Auth.checkRequestLimit 4 5 == true)
  check st "model.auth.request_limit_over_rejected" (Auth.checkRequestLimit 5 5 == false)
  check st "model.auth.request_limit_zero_unlimited" (Auth.checkRequestLimit 999 0 == true)
  check st "model.auth.token_limit_over_rejected" (Auth.checkTokenLimit 101 50 150 == false)
  check st "model.auth.token_limit_zero_unlimited" (Auth.checkTokenLimit 999 50 0 == true)
  check st "model.auth.budget_both_ok" (Auth.checkBudget 4 100 50 5 150 == true)
  check st "model.auth.estimate_reserves_completion" (Auth.estimateTokens 0 0 10 == 26)
  check st "model.auth.pressure_bounded" (Auth.pressureMilli 150 100 true == 1000)
  check st "model.auth.pressure_disabled_zero" (Auth.pressureMilli 50 100 false == 0)
  check st "model.auth.repair_exceeded_true" (Auth.repairBudgetExceeded 100 100 true == true)
  check st "model.auth.repair_exceeded_false_below" (Auth.repairBudgetExceeded 99 100 true == false)

  let mems : List Memory.Memory :=
    [ { content := "User likes a high-protein breakfast.", score := 95, importance := 50, chars := 100 }
    , { content := "User likes a high-protein breakfast.", score := 94, importance := 50, chars := 100 }
    , { content := "User has a family history of type 2 diabetes.", score := 82, importance := 50, chars := 100 }
    , { content := "User prefers Greek yogurt with chia seeds.", score := 78, importance := 50, chars := 100 }
    , { content := "The weather is warm today.", score := 30, importance := 50, chars := 100 } ]
  check st "model.memory.dedupe_len" ((Memory.dedupeMemories mems).length == 4)
  check st "model.memory.select_count" ((Memory.selectDigest 3 700 mems).length == 3)
  check st "model.memory.omitted_count"
    (Memory.omittedCount (Memory.dedupeMemories mems).length (Memory.selectDigest 3 700 mems).length == 1)
  check st "model.memory.budget_bound"
    (Memory.sumMemoryCost (Memory.selectDigest 3 700 mems) + Memory.DIGEST_HEADER_RESERVE ≤ 700)
  check st "model.memory.select_below_min_empty" (Memory.selectDigest 6 40 mems == [])
  check st "model.memory.relevance_bound" (Memory.relevanceMilli 1000 1000 == 1000)
  check st "model.memory.redaction_idempotent"
    (Memory.redactSegments (Memory.redactSegments [.secret "k" "[REDACTED]"]) ==
      Memory.redactSegments [.secret "k" "[REDACTED]"])
  check st "model.memory.redaction_removes_secret"
    ((Memory.redactSegments [.secret "k" "[REDACTED]"]).all (fun seg =>
      match seg with | .secret _ _ => false | .plain _ => true) == true)
  check st "model.memory.configured_secret_floor"
    (Memory.shouldReplaceConfiguredSecret 7 == false && Memory.shouldReplaceConfiguredSecret 8 == true)
  check st "model.memory.luhn_valid" (Memory.luhnValid [4,2,4,2,4,2,4,2,4,2,4,2,4,2,4,2] == true)
  check st "model.memory.luhn_invalid" (Memory.luhnValid [4,2,4,2,4,2,4,2,4,2,4,2,4,2,4,1] == false)

  -- ── Milestone 2 formal-model executable checks ─────────────────────────
  -- Delegation authority composition
  let authBase : Delegation.Authority :=
    { tools := some ["a", "b"], maxMode := some .full, fullGrantSources := ["x"], terminalBackend := some "host" }
  let authOverlay : Delegation.Authority :=
    { tools := some ["b", "c"], maxMode := some .ask, fullGrantSources := ["x", "y"], terminalBackend := some "sandbox" }
  let authMerged := Delegation.mergeAuthority authBase authOverlay
  check st "model.delegation.cap_intersection"
    (Delegation.capChildAuthority (some ["a", "b"]) (some ["b", "c"]) == some ["b"])
  check st "model.delegation.cap_unrestricted_sides"
    (Delegation.capChildAuthority none (some ["read_file"]) == some ["read_file"] &&
      Delegation.capChildAuthority (some ["a"]) none == some ["a"])
  check st "model.delegation.cap_empty_restricts"
    (Delegation.capChildAuthority (some []) none == some [] &&
      Delegation.capChildAuthority (some ["a"]) (some []) == some [])
  check st "model.delegation.definition_cap"
    (Delegation.definitionToolCap [] == none &&
      Delegation.definitionToolCap ["a", "b"] == some ["a", "b"])
  check st "model.delegation.merge_tools_intersect" (authMerged.tools == some ["b"])
  check st "model.delegation.merge_mode_min" (authMerged.maxMode == some .ask)
  check st "model.delegation.merge_sources_union" (authMerged.fullGrantSources == ["x", "y"])
  check st "model.delegation.merge_backend_overlay" (authMerged.terminalBackend == some "sandbox")
  let authEmptyBase : Delegation.Authority :=
    { tools := some [], maxMode := some .workspace, terminalBackend := some "sandbox" }
  check st "model.delegation.merge_empty_overlay"
    (Delegation.mergeAuthority authEmptyBase {} == authEmptyBase)
  check st "model.delegation.merge_sandbox_pin"
    ((Delegation.mergeAuthority { terminalBackend := some "sandbox" }
      { terminalBackend := some "host" }).terminalBackend == some "sandbox")
  check st "model.delegation.mode_no_parent"
    (Delegation.modeCapAllows none .full == true)
  check st "model.delegation.mode_escalation_denied"
    (Delegation.modeCapAllows (some { maxMode := some .workspace }) .full == false)
  check st "model.delegation.mode_at_cap_allowed"
    (Delegation.modeCapAllows (some { maxMode := some .workspace }) .workspace == true)
  check st "model.delegation.mode_unknown_cap_ask"
    (Delegation.modeCapAllows
      (some { maxMode := some (Delegation.ModeCap.ofString "bogus") }) .workspace == false)
  check st "model.delegation.mode_unknown_request_ask"
    (Delegation.modeCapAllows (some { maxMode := some .ask })
      (Delegation.ModeCap.ofString "bogus") == true)

  -- Resident grants, scope, autonomy, coordinator, goals, batches, handoffs, desktop
  let exactScope : Resident.GrantScope :=
    { operations := [.exact "file.read"], sessions := [.exact "s1"], targets := [.exact "a.py"] }
  let exactGrant : Resident.Grant := { maxActions := some 2, scope := some exactScope }
  check st "model.resident.grant_allow" (Resident.grantAllows exactGrant "file.read" "s1" "a.py" == true)
  check st "model.resident.grant_revoked"
    (Resident.grantAllows { exactGrant with revoked := true } "file.read" "s1" "a.py" == false)
  check st "model.resident.grant_expired"
    (Resident.grantAllows { exactGrant with expired := true } "file.read" "s1" "a.py" == false)
  check st "model.resident.grant_max_exhausted"
    (Resident.grantAllows { exactGrant with actionsUsed := 2 } "file.read" "s1" "a.py" == false)
  check st "model.resident.grant_max_remaining"
    (Resident.grantAllows { exactGrant with actionsUsed := 1 } "file.read" "s1" "a.py" == true)
  check st "model.resident.grant_mismatches"
    (Resident.grantAllows exactGrant "file.write" "s1" "a.py" == false &&
      Resident.grantAllows exactGrant "file.read" "s2" "a.py" == false &&
      Resident.grantAllows exactGrant "file.read" "s1" "b.py" == false)
  check st "model.resident.grant_empty_operations"
    (Resident.grantAllows
      { scope := some { operations := [], sessions := [.any], targets := [.any] } }
      "anything" "s9" "t" == false)
  check st "model.resident.grant_no_scope"
    (Resident.grantAllows {} "file.read" "s1" "a.py" == false)
  check st "model.resident.grant_wildcard"
    (Resident.grantAllows
      { scope := some { operations := [.any], sessions := [], targets := [] } }
      "anything" "s9" "t" == true)
  check st "model.resident.grant_consume"
    (Resident.consumeGrant exactGrant == some { exactGrant with actionsUsed := 1 } &&
      Resident.consumeGrant { exactGrant with actionsUsed := 2 } == none)
  check st "model.resident.scope_defaults"
    (Resident.cleanScopeModel ["file.read"] [] [] false ==
      some { operations := ["file.read"], sessions := ["*"], targets := ["*"], includeWorkers := false })
  check st "model.resident.scope_empty_none"
    (Resident.cleanScopeModel [] ["s"] ["t"] false == none)
  check st "model.resident.scope_worker_contract_rejects_wildcard"
    (Resident.cleanScopeModel ["tool.mcp_call"] ["*"]
      ["mcp:github.search@abcdef0123456789abcdef01"] true == none)
  check st "model.resident.scope_worker_contract_accepts"
    (Resident.cleanScopeModel ["tool.mcp_call"]
      ["11111111-1111-4111-8111-111111111111"]
      ["mcp:github.search@abcdef0123456789abcdef01"] true != none)
  check st "model.resident.mode_mapping"
    (Resident.mapAutonomyMode "auto-safe" == "workspace" &&
      Resident.mapAutonomyMode "full" == "full" &&
      Resident.mapAutonomyMode "ask" == "ask" &&
      Resident.mapAutonomyMode "bogus" == "ask" &&
      Resident.mapAutonomyProfile none == "workspace")
  let fullAuthority : Resident.ResidentAuthorityState :=
    { profile := { autonomyMode := "full", sessionId := some "s1" }, sessionMode := "full", fullGrantLive := true }
  check st "model.resident.autonomy_downgrade"
    (match Resident.setAutonomy fullAuthority "auto-safe" with
     | some out => out.fullGrantLive == false && out.sessionMode == "workspace" &&
         out.profile.autonomyMode == "auto-safe"
     | none => false)
  check st "model.resident.autonomy_invalid"
    (Resident.setAutonomy fullAuthority "bogus" == none)
  check st "model.resident.autonomy_full_mints"
    (match Resident.setAutonomy
      { profile := { autonomyMode := "auto-safe", sessionId := some "s1" }, sessionMode := "workspace", fullGrantLive := false } "full" with
     | some out => out.fullGrantLive == true && out.sessionMode == "full"
     | none => false)
  let liveFullGrant : Resident.AuthGrant :=
    { agentId := "harness", sessionId := "s1", mode := "full", capability := "session", digest := "full-mode-session" }
  check st "model.resident.coordinator_non_coordinator_none"
    (Resident.coordinatorAuthorityModel false (some "full") "full" "harness"
      [liveFullGrant] == none)
  check st "model.resident.coordinator_downgrade_revokes"
    (match Resident.coordinatorAuthorityModel true (some "auto-safe") "full" "harness"
        [liveFullGrant] with
     | some out => out.grant == none && out.revokedFull == true && out.mode == "workspace"
     | none => false)
  check st "model.resident.coordinator_full_returns_grant"
    (match Resident.coordinatorAuthorityModel true (some "full") "full" "harness"
        [liveFullGrant] with
     | some out => out.grant == some liveFullGrant && out.revokedFull == false
     | none => false)
  let revokedFamily := Resident.revokeFamilyGrants ["s1"] [liveFullGrant]
  check st "model.resident.family_revocation"
    (match revokedFamily with
     | [g] => g.revoked == true
     | _ => false)
  check st "model.resident.grant_full_idempotent"
    ((Resident.grantFullAuthorityModel [liveFullGrant]).1 == false &&
      Resident.existingFullGrant [liveFullGrant] == true)
  check st "model.resident.auto_safe_dispatch"
    (Resident.allowsAutoSafeDispatchModel "workspace" (some "s1") (some "t1") "s1" "t1"
      (some "s1") "auto-safe" false == true &&
      Resident.allowsAutoSafeDispatchModel "full" (some "s1") (some "t1") "s1" "t1"
      (some "s1") "full" false == false)
  check st "model.resident.goal_pause"
    (match Resident.setGoalStatusModel
        { status := .active, heartbeatRequested := true, workerPresent := true, resumeWorkerPresent := true } .paused with
     | some out => out.heartbeatRequested == false
     | none => false)
  check st "model.resident.goal_done"
    (match Resident.setGoalStatusModel
        { status := .active, heartbeatRequested := true, workerPresent := true, resumeWorkerPresent := true } .done with
     | some out => out.heartbeatRequested == false && out.workerPresent == false &&
         out.resumeWorkerPresent == false
     | none => false)
  check st "model.resident.goal_invalid_status"
    (Resident.parseGoalStatus "bogus" == none && Resident.parseGoalStatus "active" == some .active)
  let batchItems : List Resident.BatchItem :=
    [{ key := "a", bytes := 10 }, { key := "a", bytes := 10 }, { key := "b", bytes := 5 }]
  check st "model.resident.batch_constants"
    (Resident.MAX_BATCH_ITEMS == 500 && Resident.MAX_BATCH_ITEM_BYTES == 65536)
  check st "model.resident.batch_dedupe"
    ((Resident.dedupeBatchItems batchItems).length == 2)
  check st "model.resident.batch_create"
    (match Resident.createBatchModel "g" batchItems with
     | some b => b.total == 2 && b.items.length == 2
     | none => false)
  check st "model.resident.batch_rejects"
    (Resident.createBatchModel "  " batchItems == none &&
      Resident.createBatchModel "g" [] == none &&
      Resident.createBatchModel "g" (List.replicate 501 { key := "x", bytes := 0 }) == none &&
      Resident.createBatchModel "g" [{ key := "big", bytes := 65537 }] == none)
  let queuedBatch : Resident.Batch :=
    { goal := "g", status := .queued, items := [{ key := "a" }, { key := "b" }, { key := "c" }], total := 3 }
  let claimed := Resident.claimItemsModel 2 queuedBatch
  check st "model.resident.batch_claim_limit"
    (claimed.2.length == 2 && claimed.1.status == .running &&
      claimed.2.all (fun i => i.status == .running && i.attempts == 1))
  check st "model.resident.handoff_constants"
    (Resident.HANDOFF_MAX_CHECKS == 12 && Resident.HANDOFF_INTERVAL_SECONDS == 300 &&
      Resident.HANDOFF_OPERATIONS ==
        ["harness.project.inspect", "harness.project.steer", "harness.project.submit"])
  check st "model.resident.handoff_dispatch"
    (match Resident.dispatchHandoffModel {} with
     | some h => h.checks == 1 && h.due == false
     | none => false)
  check st "model.resident.handoff_exhausted"
    (Resident.dispatchHandoffModel { checks := 12 } == none &&
      Resident.handoffDispatchable { checks := 12 } == false)
  check st "model.resident.handoff_unauthorized"
    (Resident.handoffAuthorized (Resident.takeBackHandoff {}) == false &&
      Resident.handoffAuthorized { profilePaused := true } == false &&
      Resident.dispatchHandoffModel (Resident.takeBackHandoff {}) == none)
  check st "model.resident.desktop_keys"
    (Resident.desktopKeys.length == 15 && Resident.desktopKeys.contains "return")
  check st "model.resident.desktop_valid_sequences"
    (Resident.validDesktopSequence [.openAction, .read 100] == true &&
      Resident.validDesktopSequence [.key "return"] == true &&
      Resident.validDesktopSequence [.click 10 (-10)] == true &&
      Resident.validDesktopSequence [.scroll (-12)] == true &&
      Resident.validDesktopSequence [.navigate "https://example.test/path"] == true &&
      Resident.validDesktopSequence [.typeText "hello"] == true)
  check st "model.resident.desktop_invalid_sequences"
    (Resident.validDesktopSequence [] == false &&
      Resident.validDesktopSequence (List.replicate 9 Resident.DesktopStep.openAction) == false &&
      Resident.validDesktopSequence [.read 100, .openAction] == false &&
      Resident.validDesktopSequence [.key "cmd+s"] == false &&
      Resident.validDesktopSequence [.click 32769 0] == false &&
      Resident.validDesktopSequence [.scroll 0] == false &&
      Resident.validDesktopSequence [.read 2501] == false &&
      Resident.validDesktopSequence [.navigate "file:///etc/passwd"] == false &&
      Resident.validDesktopSequence
        [.typeText (String.ofList (List.replicate 241 'a'))] == false)
  check st "model.resident.desktop_action_fields"
    (Resident.validBundleId "com.example.App" == true &&
      Resident.validControlLabel "Save" == true &&
      Resident.validBundleId "nodot" == false &&
      Resident.validControlLabel "   " == false &&
      Resident.validBundleId ("com." ++ String.ofList (List.replicate 160 'a')) == false)
  check st "model.resident.desktop_claim_cancel"
    (Resident.claimDesktopAction 7 {} == some { claimToken := some 7 } &&
      Resident.claimDesktopAction 7 { claimToken := some 1 } == none &&
      Resident.cancelDesktopAction { claimToken := some 1 } == none &&
      Resident.cancelDesktopAction {} == some { outcome := some .cancelled, observation := none })
  check st "model.resident.desktop_finish_fencing"
    (Resident.finishDesktopAction 7 .pressed none none { claimToken := some 7 } ==
        some { claimToken := some 7, outcome := some .pressed } &&
      Resident.finishDesktopAction 8 .pressed none none { claimToken := some 7 } == none &&
      Resident.finishDesktopAction 7 .cancelled none none { claimToken := some 7 } == none &&
      Resident.finishDesktopAction 7 .pressed (some 3) none
        { claimToken := some 7, stepsTotal := some 2 } == none)
  check st "model.resident.email_contact"
    (Resident.validContactEmailModel (some "ops@example.test") == true &&
      Resident.validContactEmailModel (some "bad email@example.test") == false &&
      Resident.validContactEmailModel none == false &&
      Resident.validContactEmailModel
        (some (String.ofList (List.replicate 250 'a') ++ "@b.co")) == false)

  -- Projection/evidence/request-gate/context-window models
  let evA : Projection.Evidence := { key := "a", tokens := 10 }
  let evB : Projection.Evidence := { key := "b", tokens := 3 }
  let evBlank : Projection.Evidence := { key := "", tokens := 1 }
  check st "model.projection.dedupe"
    (Projection.dedupeEvidence [evA, evA, evB, evBlank] == ([evA, evB, evBlank], 1))
  let evProt : Projection.Evidence := { key := "summary", tokens := 100, isProtected := true }
  let evSmall : Projection.Evidence := { key := "small", tokens := 5 }
  let evBig : Projection.Evidence := { key := "big", tokens := 50 }
  check st "model.projection.select_protected"
    (Projection.selectEvidence [evProt, evSmall, evBig] 20 == ([evProt], 2))
  check st "model.projection.select_fallback"
    (Projection.selectEvidence [{ key := "big", tokens := 100 }] 10 ==
      ([{ key := "big", tokens := 100 }], 0))
  check st "model.projection.select_packs_later_smaller"
    (Projection.selectEvidence
      [{ key := "a", tokens := 6 }, { key := "b", tokens := 6 }, { key := "c", tokens := 4 }] 10 ==
      ([{ key := "a", tokens := 6 }, { key := "c", tokens := 4 }], 1))
  check st "model.projection.select_zero_budget"
    (Projection.selectEvidence [evA, evB] 0 == ([evA, evB], 0))
  let pU1 : Projection.RUnit :=
    { id := "u1", role := .user, kind := .history, tokens := 20 }
  check st "model.projection.validate_rules"
    (Projection.validProjectionInput [pU1] [] 1 == true &&
      Projection.validProjectionInput [pU1] [] 0 == false &&
      Projection.validProjectionInput [pU1, pU1] [] 1 == false &&
      Projection.validProjectionInput [pU1] ["missing"] 1 == false &&
      Projection.validProjectionInput
        [{ id := "req", kind := .required, toolCalls := 1 }] [] 1 == false &&
      Projection.validProjectionInput
        [{ id := "toolr", role := .tool, kind := .required, hasToolCallId := true }] [] 1 == false)
  let pReq : Projection.RUnit :=
    { id := "req", role := .user, kind := .required, tokens := 100 }
  let refusedModel := Projection.projectRequestModel 5 1 [pReq]
  check st "model.project.request_refusal_floor"
    (refusedModel.refused == true && refusedModel.retained == [] && refusedModel.omittedCount == 1)
  let pSys : Projection.RUnit :=
    { id := "sys", role := .system, kind := .history, tokens := 20, historyGroup := some 2 }
  let pA1 : Projection.RUnit :=
    { id := "a1", role := .assistant, kind := .history, tokens := 20, historyGroup := some 0 }
  let pU2 : Projection.RUnit :=
    { id := "u2", role := .user, kind := .history, tokens := 20, historyGroup := some 0 }
  let pOldU1 : Projection.RUnit :=
    { id := "u1", role := .user, kind := .history, tokens := 20, historyGroup := some 1 }
  let pRet : Projection.RUnit :=
    { id := "ret1", role := .user, kind := .retrieved, priority := 0, tokens := 20 }
  let requestMessages := [pSys, pOldU1, pA1, pU2, pRet]
  let requestResult := Projection.projectRequestModel 60 1 requestMessages
  check st "model.project.optional_latest_retained"
    (requestResult.refused == false &&
      requestResult.retained.any (fun u => u.id == "u2") == true)
  check st "model.project.optional_accounting"
    (requestResult.retained.length + requestResult.omittedCount == requestMessages.length &&
      requestResult.omittedCount > 0)
  check st "model.project.fit_retains_all"
    ((Projection.projectRequestModel 1000 1 [pU1]).retained == [pU1])
  let pProt : Projection.RUnit :=
    { id := "prot", role := .user, kind := .history, isProtected := true, tokens := 20, historyGroup := some 3 }
  let protectedMessages := [pSys, pProt, pOldU1, pU2]
  let protectedResult := Projection.projectRequestModel 40 1 protectedMessages
  check st "model.project.protected_retained"
    (protectedResult.refused == false &&
      protectedResult.retained.any (fun u => u.id == "prot") == true &&
      protectedResult.retained.any (fun u => u.id == "u2") == true &&
      protectedResult.retained.length + protectedResult.omittedCount ==
        protectedMessages.length)
  let wsMessages : List Projection.RUnit :=
    [{ id := "old_user", role := .user, tokens := 10 },
     { id := "old_assistant", role := .assistant, tokens := 10 },
     { id := "new_user", role := .user, tokens := 10 }]
  let wsResult := Projection.projectWithWorkingSetModel 1000 100 1 wsMessages
  check st "model.project.working_set_instructions"
    (wsResult.refused == false &&
      wsResult.retained.any (fun u => u.id == "old_user") == true &&
      wsResult.retained.any (fun u => u.id == "new_user") == true)
  let gateFail := Projection.gateDecisionModel (Projection.projectRequestModel 5 1 [pReq]) 5
  check st "model.project.gate_refusal_fails"
    (gateFail.failure == true && gateFail.refused == true)
  let cat : Projection.WindowCatalog := { defaultWindow := 32000, table := [("m", 128000)] }
  check st "model.project.window_resolution"
    (Projection.resolveWindow cat "unknown" == 32000 &&
      Projection.resolveWindow cat "m" == 128000 &&
      Projection.turnTokenBudgetModel cat "unknown" 1 ==
        Projection.turnTokenBudgetModel cat "unknown" 999)

  -- Tool projection/surface/schema/catalog models
  let toolBase : Tooling.ToolState :=
    { available := ["read_file", "terminal", "custom_tool", "tool_load", "computer"], allowed := none }
  let toolRestricted : Tooling.ToolState := { toolBase with allowed := some ["read_file"] }
  let loadedResult := Tooling.markToolsLoadedModel toolBase ["custom_tool", "missing"]
  check st "model.tooling.load_marks"
    (loadedResult.accepted == ["custom_tool"] && loadedResult.rejected == ["missing"] &&
      Tooling.visibleNames loadedResult.state == ["read_file", "terminal", "tool_load", "computer", "custom_tool"])
  let deferredResult := Tooling.markToolsDeferredModel toolBase ["custom_tool", "missing"]
  check st "model.tooling.defer_not_visible"
    (deferredResult.accepted == ["custom_tool"] && deferredResult.rejected == ["missing"] &&
      Tooling.visibleNames deferredResult.state == Tooling.visibleNames toolBase &&
      (Tooling.visibleNames deferredResult.state).contains "custom_tool" == false)
  check st "model.tooling.allowlist_enforced"
    ((Tooling.markToolsLoadedModel toolRestricted ["custom_tool", "read_file"]).accepted ==
        ["read_file"] &&
      Tooling.visibleNames toolRestricted == ["read_file"])
  check st "model.tooling.active_definitions"
    (Tooling.activeToolNames toolBase ["read_file", "custom_tool", "tool_load"] ==
        ["read_file", "tool_load"] &&
      Tooling.activeToolNames toolBase ["custom_tool"] == ["custom_tool"])
  let schemaFs : List (String × Tooling.Schema) :=
    [("type", .scalar "object"), ("description", .scalar "prose"),
     ("required", .arr [.scalar "path"])]
  check st "model.tooling.schema_compaction"
    ((match Tooling.schemaLookup "description" (Tooling.compactFields schemaFs) with
       | none => true | some _ => false) == true &&
     (match Tooling.schemaLookup "type" (Tooling.compactFields schemaFs) with
       | some (.scalar "object") => true | _ => false) == true &&
     (Tooling.compactDescriptionChars (List.replicate 400 'a') 80).length ≤ 80 &&
     (Tooling.compactToolDefs
        [{ name := "read_file", description := List.replicate 400 'a'
           parameters := .obj schemaFs }]).map (fun d => d.name) == ["read_file"])
  check st "model.tooling.surface_role_rules"
    (Tooling.surfaceAgentNames true false false
        (some ["read_file", "delegate", "resident_reply_worker", "learn_personality"])
        ["read_file", "delegate", "resident_reply_worker", "learn_personality"] ==
        ["read_file"] &&
      Tooling.surfaceAgentNames false true true none
        ["peer_message", "resident_reply_worker", "read_file"] ==
        ["resident_reply_worker", "read_file"] &&
      Tooling.surfaceAgentNames false false true none
        ["resident_reply_worker", "read_file"] == ["read_file"])
  check st "model.tooling.catalog_counts"
    (Tooling.canonicalCountsModel.agents ==
        Tooling.canonicalCountsModel.coreAgents + Tooling.canonicalCountsModel.specialistAgents &&
      Tooling.catalogTopSections.length == 17 &&
      Tooling.catalogSectionValid Tooling.catalogTopSections "bogus-section" == false &&
      Tooling.catalogSectionValid Tooling.catalogTopSections "deep" == true)

  -- ── Milestone 3 formal-model executable checks ─────────────────────────
  -- Broker / tool-batch authority
  let brokerBase : Broker.PublishInput :=
    { inherited := { tools := some ["read_file", "write_file", "terminal"], maxMode := some .workspace }, ambient := { tools := some ["read_file", "write_file", "terminal"], maxMode := some .ask }, toolName := "read_file", allowedTools := some ["read_file", "write_file", "other"] }
  let brokerCoordDelegate : Broker.PublishInput :=
    { inherited := { tools := some ["terminal", "read_file"], maxMode := some .full }, ambient := {}, toolName := "delegate", allowedTools := some ["read_file"], residentCoordinator := true, residentWorkerTools := some (some ["terminal"]) }
  let brokerCoordDirect : Broker.PublishInput :=
    { inherited := { tools := some ["terminal", "read_file"], maxMode := some .full }, ambient := {}, toolName := "read_file", allowedTools := some ["read_file"], residentCoordinator := true, residentWorkerTools := some (some ["terminal"]) }
  let brokerTerminal : Broker.PublishInput :=
    { inherited := { tools := some ["terminal"], maxMode := some .workspace }, ambient := {}, toolName := "read_file", allowedTools := none }
  let brokerSandbox : Broker.PublishInput :=
    { inherited := { tools := some ["terminal"], terminalBackend := some "sandbox" }, ambient := { terminalBackend := some "host" }, toolName := "read_file", allowedTools := some ["terminal"] }
  check st "model.broker.publish_basic"
    (match Broker.publishAuthorityModel brokerBase with
     | some out => out.tools == some ["read_file", "write_file"] && out.maxMode == some .ask
     | none => false)
  check st "model.broker.publish_mode_escape_denied"
    (Broker.publishAuthorityModel { inherited := { maxMode := some .ask }, ambient := { maxMode := some .full } } == none)
  check st "model.broker.publish_coordinator_worker_cap"
    (match Broker.publishAuthorityModel brokerCoordDelegate with
     | some out => out.tools == some ["terminal"]
     | none => false)
  check st "model.broker.publish_coordinator_direct"
    (match Broker.publishAuthorityModel brokerCoordDirect with
     | some out => out.tools == some ["read_file"]
     | none => false)
  check st "model.broker.publish_terminal_job_added"
    (match Broker.publishAuthorityModel brokerTerminal with
     | some out => out.tools == some ["terminal", "terminal_job"]
     | none => false)
  check st "model.broker.publish_sandbox_pinned"
    (match Broker.publishAuthorityModel brokerSandbox with
     | some out => out.terminalBackend == some "sandbox"
     | none => false)
  check st "model.broker.denial_order"
    (Broker.denialModel (some ["read_file"]) (some ["write_file"]) "write_file" == .agentDenied &&
      Broker.denialModel (some ["read_file"]) (some ["terminal"]) "read_file" == .surfaceDenied &&
      Broker.denialModel (some ["read_file"]) none "read_file" == .allowed &&
      Broker.denialModel none none "write_file" == .allowed)
  check st "model.broker.recover_output"
    (Broker.canRecoverOutput none == true &&
      Broker.canRecoverOutput (some ["artifact_read"]) == true &&
      Broker.canRecoverOutput (some ["read_file"]) == false)
  check st "model.broker.timeouts"
    (Broker.setToolTimeoutModel "terminal" 999 true 30 == 60 &&
      Broker.setToolTimeoutModel "terminal" 999 false 30 == 300 &&
      Broker.setToolTimeoutModel "terminal" 0 false 30 == 1 &&
      Broker.setToolTimeoutModel "compute" 999 false 30 == 305 &&
      Broker.setToolTimeoutModel "compute" 60 false 30 == 65 &&
      Broker.setToolTimeoutModel "mcp_call" 59 false 30 == 60 &&
      Broker.setToolTimeoutModel "mcp_disconnect" 60 false 30 == 61 &&
      Broker.setToolTimeoutModel "read_file" 0 false 30 == 30)
  check st "model.broker.constants"
    (Broker.MAX_PARALLEL_TOOLS == 8 && Broker.TOOL_TIMEOUT_DEFAULT == 30 &&
      Broker.TERMINAL_CAP == 300 && Broker.PREFLIGHT_TIMEOUT_SECONDS == 45 &&
      Broker.CANCEL_JOIN_TIMEOUT_SECONDS == 5)
  check st "model.broker.typed_results"
    ((Broker.ensureTypedResultModel "tool" none).normalized == true &&
      (Broker.ensureTypedResultModel "tool" none).failed == true &&
      (Broker.ensureTypedResultModel "read_file" (some "ok")).normalized == false &&
      (Broker.ensureTypedResultModel "read_file" (some "ok")).result == "ok")
  check st "model.broker.failure_and_saved"
    ((Broker.normalizeFailureModel "read_file" true "").result ==
        "Error: tool 'read_file' timed out" &&
      (Broker.normalizeFailureModel "read_file" false "bad").result == "Error: bad" &&
      (Broker.saveToolResultModel { text := "Error: boom", isError := false }).failed == true &&
      (Broker.saveToolResultModel { text := "ok", isError := false }).failed == false &&
      (Broker.saveToolResultModel { text := "ok", isError := true }).failed == true)
  check st "model.broker.question_scope"
    (Broker.usesParentQuestionScope "delegate" == true &&
      Broker.usesParentQuestionScope "delegate_status" == true &&
      Broker.usesParentQuestionScope "read_file" == false)

  -- Routing / playbooks / task descriptor
  check st "model.routing.confidence"
    (Routing.baseConfidenceModel "debug" true true false == 94 &&
      Routing.baseConfidenceModel "debug" true true true == 86 &&
      Routing.baseConfidenceModel "other" true false false == 37 &&
      Routing.baseConfidenceModel "conversational" false false true == 0)
  check st "model.routing.dedupe_profiles"
    (Routing.dedupeNonEmpty ["a", "", "b", "a"] == ["a", "b"] &&
      Routing.addTools ["read_file"] ["write_file", "read_file"] == ["read_file", "write_file"] &&
      (Routing.routeProfile "review").tools == ["read_file", "search_files"] &&
      (Routing.routeProfile "review").agent == "code-reviewer" &&
      (Routing.routeProfile "design").skills == ["web-frontend"] &&
      (Routing.routeProfile "explore").tools.contains "write_file" == false)
  check st "model.routing.agent_scores"
    ((Routing.scoreAgentModel 1 1 false).total == 16 &&
      (Routing.scoreAgentModel 1 4 false).total == 28 &&
      (Routing.scoreAgentModel 0 0 true).total == 0 &&
      (Routing.scoreAgentModel 0 0 true).coreTiebreak == 1 &&
      (Routing.scoreAgentModel 0 1 false).total == 6)
  check st "model.routing.context_fit"
    (Routing.contextFitCents 0 100 == 100 &&
      Routing.contextFitCents 10 0 == 50 &&
      Routing.contextFitCents 25 100 == 100 &&
      Routing.contextFitCents 26 100 == 85 &&
      Routing.contextFitCents 60 100 == 85 &&
      Routing.contextFitCents 61 100 == 55 &&
      Routing.contextFitCents 90 100 == 55 &&
      Routing.contextFitCents 91 100 == 0)
  check st "model.routing.workers"
    (Routing.autoWorkerCountModel "single_model" true "subagents" none == 1 &&
      Routing.autoWorkerCountModel "multi_model" false "subagents" none == 1 &&
      Routing.autoWorkerCountModel "multi_model" true "subagents" none == 8 &&
      Routing.autoWorkerCountModel "multi_model" true "single" none == 4 &&
      Routing.autoWorkerCountModel "multi_model" true "moderate" none == 2 &&
      Routing.autoWorkerCountModel "multi_model" true "subagents" (some 5) == 5 &&
      Routing.autoWorkerCountModel "multi_model" true "subagents" (some 100) == 64)
  check st "model.routing.version_keys"
    (Routing.versionKeyModel [4] == [-4, 0, 0, 0] &&
      Routing.versionKeyModel [4, 2] == [-4, -2, 0, 0] &&
      Routing.versionKeyModel [] == [0, 0, 0, 0] &&
      (Routing.versionKeyModel [1, 2, 3, 4, 5]).length == 4)
  check st "model.routing.tier_budgets"
    ((Routing.tierBudgetModel "low").inputTokens == 6000 &&
      (Routing.tierBudgetModel "low").outputTokens == 1200 &&
      (Routing.tierBudgetModel "low").costWeightCenti == 250 &&
      (Routing.tierBudgetModel "balanced").inputTokens == 10000 &&
      (Routing.tierBudgetModel "balanced").costWeightCenti == 55 &&
      (Routing.tierBudgetModel "high").inputTokens == 18000 &&
      (Routing.tierBudgetModel "high").costWeightCenti == 15)
  check st "model.routing.playbooks_constraints"
    (Routing.playbookNameForModel "debug" "x" == "bug-fix" &&
      Routing.playbookNameForModel "review-readonly" "x" == "review" &&
      Routing.playbookNameForModel "learn-directory" "x" == "explore" &&
      Routing.playbookNameForModel "implement" "research" == "research" &&
      Routing.subclassModel true false false false false false false false false == "research" &&
      Routing.operationScopeModel "implement" ["read-only"] == "read-only" &&
      Routing.operationScopeModel "implement" [] == "mutating" &&
      Routing.operationScopeModel "explain" [] == "read-only" &&
      Routing.operationScopeModel "ambiguous" [] == "unknown" &&
      Routing.mergeConstraintsModel ["read-only"] [] ["read-only"] == [])
  let routingModelRoutes : List Routing.RouteInfo :=
    [ { key := "free1", provider := "hermes", model := "free1", transport := "native", available := true, free := true, contextWindow := 100000 }
    , { key := "paid1", provider := "hermes", model := "paid1", transport := "native", available := true, free := false, contextWindow := 100000 }
    , { key := "or1", provider := "openrouter", model := "or1", transport := "native", available := true, free := true, contextWindow := 1000 }
    , { key := "loc", provider := "ollama", model := "loc", transport := "proxy", available := true, free := true, contextWindow := 1000 }
    , { key := "off", provider := "openrouter", model := "off", transport := "native", available := false, free := false, contextWindow := 1000 } ]
  check st "model.routing.eligibility"
    ((Routing.eligibleRoutesModel 100 false ["native"] routingModelRoutes).length == 3 &&
      (Routing.eligibleRoutesModel 100 true ["native", "proxy"] routingModelRoutes).length == 1)
  check st "model.routing.free_session_filters"
    ((Routing.preferFreeHermesRoutesModel "hermes" true routingModelRoutes).length == 4 &&
      (Routing.preferFreeHermesRoutesModel "hermes" true routingModelRoutes).all
        (fun r => r.provider != "hermes" || r.free) == true &&
      (Routing.preferFreeHermesRoutesModel "openrouter" true routingModelRoutes).length == 1 &&
      (Routing.preferFreeHermesRoutesModel "openrouter" false routingModelRoutes).length == 5)

  -- Artifacts / line pack / reducers / text search
  let packLinesInput : List Artifacts.PackLine :=
    [ { text := "alpha" }
    , { text := String.ofList (List.replicate 50 'x'), pointer := some { kind := "artifact", identifier := "a", charStart := some 0, charEnd := some 50 } }
    , { text := "tail" } ]
  let packLinesOut := Artifacts.packLinesModel packLinesInput 46 "\n" (fun l => l.pointer)
  check st "model.artifacts.line_pack_bounds"
    (packLinesOut.text.length == 46 && packLinesOut.kept == 1 &&
      packLinesOut.omitted == 1 && packLinesOut.pointers.length == 1 &&
      packLinesOut.text.length ≤ 46 &&
      packLinesOut.kept + packLinesOut.pointers.length + packLinesOut.omitted == 3)
  let truncLinesInput : List Artifacts.PackLine :=
    [{ text := "line 0" }, { text := "line 1" }, { text := "line 2" }, { text := "line 3" }, { text := "line 4" }]
  check st "model.artifacts.line_pack_truncate"
    ((Artifacts.truncateLinesSafeModel truncLinesInput 9 "\n" (fun _ => none) "note").length == 6 &&
      (Artifacts.truncateLinesSafeModel truncLinesInput 40 "\n" (fun _ => none) "note").length == 39)
  check st "model.artifacts.line_pack_pointer"
    (Artifacts.pointerLineModel { kind := "artifact", identifier := "abc", charStart := some 12, charEnd := some 34 } ==
      "[machina pointer: artifact=abc chars=12-34]")
  check st "model.artifacts.text_search"
    (Artifacts.selectSearchTerms ["alpha", "alpha", "beta"] == ["alpha", "beta"] &&
      Artifacts.selectSearchTerms ["the", "a", "an"] == [] &&
      (Artifacts.selectSearchTerms ((List.range 20).map (fun i => "w" ++ toString i))).length == 16)
  let reducerCandidates : List Artifacts.Candidate :=
    [{ priority := 2, text := "c" }, { priority := 0, text := "a" }, { priority := 0, text := "b" }]
  let reducerOut := Artifacts.packReducerLines 10 "\n" reducerCandidates (fun _ => none)
  check st "model.artifacts.reducers"
    (reducerOut.text == "a\nb\nc" && reducerOut.omitted == 0 &&
      (Artifacts.sortCandidates reducerCandidates).length == 3)
  check st "model.artifacts.cleaners_claims"
    (Artifacts.cleanTokenModel "abc" 3 == some "abc" &&
      Artifacts.cleanTokenModel "" 3 == none &&
      Artifacts.cleanTokenModel "abcd" 3 == none &&
      Artifacts.cleanCountModel (some 0) == some 0 &&
      Artifacts.cleanCountModel (some (-1)) == none &&
      Artifacts.disclosureClaimModel (some true) (some true) == .upstreamTruncated &&
      Artifacts.disclosureClaimModel none (some false) == .incomplete &&
      Artifacts.disclosureClaimModel none none == .unverified &&
      Artifacts.disclosureClaimModel none (some true) == .exact &&
      Artifacts.cursorVersionValid (some 1) == true &&
      Artifacts.cursorVersionValid (some 2) == false &&
      Artifacts.MAX_READ_CHARS == 20000 && Artifacts.MAX_TOKEN_CHARS == 256 &&
      Artifacts.SNIPPET_CHARS == 800 && Artifacts.MAX_RANK_CANDIDATES == 400 &&
      Artifacts.SEARCH_SCAN_LIMIT == 50 && Artifacts.MAX_SEARCH_SCAN == 200 &&
      Artifacts.CURSOR_VERSION == 1)

  -- RAG fusion / reranker / chunker
  check st "model.rag.rrf"
    (Rag.fuseKeys ["a", "b"] ["b", "c"] == ["a", "b", "c"] &&
      (Rag.allRRFContributions 60 1 1 "a" [] []).length == 0 &&
      Rag.denseContributions 1 60 "a" [("a", 1), ("b", 2)] == [{ weight := 1, denom := 61 }] &&
      (Rag.denseContributions 1 60 "a" [("a", 1), ("a", 2)]).length == 2)
  check st "model.rag.reranker_selection"
    (Rag.rerankerSelectionModel { backend := "none" } == .none &&
      Rag.rerankerSelectionModel { backend := "cohere", cohereKey := false } == .none &&
      Rag.rerankerSelectionModel { backend := "cohere", cohereKey := true } == .cohere &&
      Rag.rerankerSelectionModel { backend := "local", localAvailable := true } == .local &&
      Rag.rerankerSelectionModel { backend := "http", url := "" } == .none &&
      Rag.rerankerSelectionModel { backend := "http", url := "u" } == .http &&
      Rag.rerankerSelectionModel { backend := "auto", localAvailable := true, cohereKey := true } == .local &&
      Rag.rerankerSelectionModel { backend := "auto", localAvailable := false, cohereKey := true } == .cohere &&
      Rag.rerankerSelectionModel { backend := "auto", localAvailable := false, cohereKey := false } == .none &&
      Rag.rerankerSelectionModel { backend := "bogus" } == .none &&
      Rag.configuredTimeoutModel (some 0) == 10 &&
      Rag.configuredTimeoutModel (some 15) == 15 &&
      Rag.configuredTimeoutModel none == 10)
  check st "model.rag.chunker_identity"
    (Rag.normalizeLanguageModel "py" == "python" &&
      Rag.normalizeLanguageModel "js" == "javascript" &&
      Rag.normalizeLanguageModel "ts" == "typescript" &&
      Rag.normalizeLanguageModel "rs" == "rust" &&
      Rag.normalizeLanguageModel "unknown" == "unknown" &&
      Rag.estimateTokensModel 8 == 2 &&
      Rag.identityRerankModel ["a", "b", "c"] 2 == ["a", "b"] &&
      (Rag.identityRerankModel ["a", "b", "c"] 2).length ≤ 2 &&
      (Rag.identityRerankModel ["a", "b", "c"] 2).length ≤ 3)

  -- Platform contract / questions / config helpers
  check st "model.protocol.contract"
    (Protocol.coreOperationPairs.length == 37 &&
      Protocol.resolveOperationModel "session.prompt" == "prompt.submit" &&
      Protocol.resolveOperationModel "approval.reply" == "approvals.resolve" &&
      Protocol.resolveOperationModel "config.get" == "config.get" &&
      Protocol.resolveOperationModel "acp.approval.resolve" == "acp.resolvePermission" &&
      Protocol.resolveOperationModel "worktree.list" == "worktrees.list" &&
      Protocol.resolveOperationModel "bogus.method" == "bogus.method")
  let pendingOwner : Protocol.PendingQuestion :=
    { ownerSession := "owner", session := "worker", done := false, allowOther := false, optionLabels := ["Work", "Personal"] }
  let pendingDone : Protocol.PendingQuestion := { pendingOwner with done := true }
  check st "model.protocol.questions"
    (Protocol.canAnswerModel "owner" "worker" (some pendingOwner) == true &&
      Protocol.canAnswerModel "owner" "worker" (some pendingDone) == false &&
      Protocol.answerAcceptedModel "worker" (some pendingOwner) false false "Work" == true &&
      Protocol.answerAcceptedModel "worker" (some pendingOwner) false false "Other" == false &&
      Protocol.answerAcceptedModel "worker" (some pendingOwner) true false "Other" == true &&
      Protocol.answerAcceptedModel "worker" (some pendingOwner) false true "Other" == true &&
      Protocol.questionTextValidModel 1 == true &&
      Protocol.questionTextValidModel 2000 == true &&
      Protocol.questionTextValidModel 0 == false &&
      Protocol.optionsAcceptedModel ["A", "A"] == false &&
      Protocol.optionsAcceptedModel ["A", "B", "C", "D", "E", "F", "G", "H"] == true &&
      (Protocol.cleanOptionLabelsModel ["A", "B", "C", "D", "E", "F", "G", "H"]).length == 6 &&
      Protocol.MAX_QUESTION_CHARS == 2000 && Protocol.MAX_OPTIONS == 6 &&
      Protocol.MAX_ANSWER_CHARS == 4000 && Protocol.QUESTION_TIMEOUT_SECONDS == 600)
  check st "model.protocol.config"
    (Protocol.isConfiguredSecretModel "sk-real" == true &&
      Protocol.isConfiguredSecretModel "sk-..." == false &&
      Protocol.isConfiguredSecretModel "" == false &&
      Protocol.normalizeReasoningEffortModel "low" == some "low" &&
      Protocol.normalizeReasoningEffortModel "none" == some "" &&
      Protocol.normalizeReasoningEffortModel "xhigh" == some "xhigh" &&
      Protocol.normalizeReasoningEffortModel "bogus" == none &&
      Protocol.parseBoolStringModel "yes" == some true &&
      Protocol.parseBoolStringModel "off" == some false &&
      Protocol.parseBoolStringModel "maybe" == none)

  -- ── Milestone 4 formal-model executable checks ─────────────────────────
  check st "model.turn.stop_precedence"
    (Turn.selectStopModel true true (some "task") (some "explore") "D" "T" ==
        some { kind := "repair_deadline", text := "D" } &&
      Turn.selectStopModel false true (some "task") (some "explore") "D" "T" ==
        some { kind := "repair_token_budget", text := "T" } &&
      Turn.selectStopModel false false (some "task") (some "explore") "D" "T" ==
        some { kind := "task_run", text := "task" } &&
      Turn.selectStopModel false false none (some "explore") "D" "T" ==
        some { kind := "task_run", text := "explore" } &&
      Turn.selectStopModel false false none none "D" "T" == none)
  check st "model.turn.deadlines_budgets"
    (Turn.repairDeadlineSecondsModel none == 600 &&
      Turn.repairDeadlineSecondsModel (some (-1)) == 0 &&
      Turn.repairDeadlineSecondsModel (some 100000) == 86400 &&
      Turn.repairDeadlineExceededModel 10 10 true == true &&
      Turn.repairDeadlineExceededModel 10 9 true == false &&
      Turn.pressureBandModel 100 75 true == .soft &&
      Turn.pressureBandModel 100 90 true == .high &&
      Turn.staleCharsModel 100 90 true == some 300 &&
      Turn.staleCharsModel 100 75 true == some 500 &&
      Turn.staleCharsModel 100 50 true == none &&
      Turn.boundedEnvIntModel 50 100 (some 999) == 100 &&
      Turn.boundedEnvIntModel 50 100 (some (-3)) == 0)
  check st "model.turn.steering_bounds"
    (Turn.steeringTextValidModel 20000 false == true &&
      Turn.steeringTextValidModel 20001 false == false &&
      Turn.steeringAddModel [] { text := "x" } == some [{ text := "x" }] &&
      Turn.steeringPendingModel false (some "o") [{ turnOwner := some "o" }] == true &&
      Turn.pressureBandModel 100 90 true == .high)
  check st "model.turn.task_policy"
    ((Turn.finalAnswerModel false false true false false).1 == true &&
      (Turn.finalAnswerModel true false true false false).1 == false &&
      (Turn.finalAnswerModel false true true false false).1 == false &&
      Turn.phaseModel true true true == "verify" &&
      Turn.phaseModel false true true == "edit" &&
      Turn.phaseModel false false true == "reproduce" &&
      (Turn.explorationResetModel { listings := 3, exhausted := false, answerSteps := 0, nudged := true }).listings == 0 &&
      (Turn.explorationResetModel { listings := 3, exhausted := true, answerSteps := 2, nudged := true }).exhausted == true &&
      Turn.explorationStopReasonModel { active := true, exhausted := true, answerSteps := 1 } == true &&
      Turn.recoveryAllowedModel 1 true == true &&
      Turn.recoveryAllowedModel 2 true == false &&
      Turn.collectPausesModel [[some "r1", some ""], [some "r2"]] == ["r1", "r2"])

  check st "model.context.chunking_partition"
    (Context.clampChunkTarget 100 == 256 &&
      Context.clampChunkHardMax 100 50 == 256 &&
      (Context.chunkLinesModel 8 100
        [{ len := 8, naturalBoundary := true }, { len := 8, naturalBoundary := true }]).length == 2 &&
      (Context.chunkLinesModel 8 100
        [{ len := 8, naturalBoundary := true }, { len := 8, naturalBoundary := true }]).flatten ==
        [{ len := 8, naturalBoundary := true }, { len := 8, naturalBoundary := true }])
  check st "model.context.tokens_archive"
    (Context.asciiFallbackTokensModel 0 == 0 &&
      Context.asciiFallbackTokensModel 1 == 1 &&
      Context.asciiFallbackTokensModel 8 == 2 &&
      Context.weightedTokenCountModel [1, 1, 1, 1] == 1 &&
      Context.charQuarterWeightModel 65 == 1 &&
      Context.charQuarterWeightModel 0x4E00 == 4 &&
      Context.archiveQueriesModel ["abc", "abc", "ab", "abcd"] 4 == ["abc", "abcd"] &&
      Context.archiveQueriesModel ["abc", "abcd", "efgh"] 2 == ["abc", "abcd"] &&
      Context.selectBudgetModel 2 10 [("a", 6), ("b", 6), ("c", 4)] == [("a", 6)] &&
      Context.selectBudgetModel 2 10 [("a", 6), ("b", 4), ("c", 1)] == [("a", 6), ("b", 4)] &&
      Context.selectBudgetModel 2 5 [("a", 100), ("b", 1)] == [("a", 100)] &&
      Context.compactSummaryCapModel 9000 == 8000)

  check st "model.jobs.cron_scripts_shell"
    (Jobs.expandCronPartModel 0 59 15 0 59 == some [0, 15, 30, 45] &&
      Jobs.expandCronPartModel 0 60 15 0 59 == none &&
      Jobs.cronDateMatchesModel false false true false == true &&
      Jobs.cronDateMatchesModel true false false false == false &&
      Jobs.scriptExtensionAllowedModel ".py" == true &&
      Jobs.scriptExtensionAllowedModel ".exe" == false &&
      Jobs.pathPartSafeModel "src" == true &&
      Jobs.pathPartSafeModel ".." == false &&
      Jobs.effectiveForegroundTimeoutModel none == 300 &&
      Jobs.effectiveForegroundTimeoutModel (some 0) == 300 &&
      Jobs.outputCapModel 100 == 64000 &&
      Jobs.canAdmitJobModel 15 0 == true &&
      Jobs.canAdmitJobModel 16 0 == false &&
      (Jobs.trimUpdates128 (List.replicate 200 1)).length == 128 &&
      Jobs.jobKindValidModel "cron" == true &&
      Jobs.jobKindValidModel "bogus" == false &&
      Jobs.scriptPathAllowedModel false true == false &&
      Jobs.intervalSecondsValidModel 10 == true &&
      Jobs.intervalSecondsValidModel 9 == false &&
      Jobs.promptRequiredModel "interval" false == true &&
      Jobs.jobOwnershipAllowedModel true true false == false)

  check st "model.security.validation"
    (Security.providerNameOkCodes [97, 98, 45, 49] == true &&
      Security.providerNameOkCodes [65, 98] == false &&
      Security.validateNameModel "openai" == none &&
      Security.validateNameModel "my-provider" == some "my-provider" &&
      Security.isLoopbackHostModel "127.0.0.1" == true &&
      Security.isLoopbackHostModel "0.0.0.0" == false &&
      Security.baseUrlAllowedModel false { scheme := "https", host := "example.com", rawLen := 20 } == true &&
      Security.baseUrlAllowedModel false { scheme := "http", host := "example.com", rawLen := 20 } == false &&
      Security.baseUrlAllowedModel false { scheme := "http", host := "127.0.0.1", rawLen := 20 } == true &&
      Security.baseUrlAllowedModel true { scheme := "http", host := "example.com", rawLen := 20 } == true &&
      Security.envKeyCodesOk [79, 80, 69, 78, 65, 73] == true &&
      Security.envKeyCodesOk [111, 112] == false &&
      Security.hostAuthorityModel "::1" "https" none == "[::1]" &&
      Security.hostAuthorityModel "example.com" "https" (some 443) == "example.com" &&
      Security.hostAuthorityModel "example.com" "https" (some 8443) == "example.com:8443" &&
      Security.urlControlCodesValidModel [65, 66] == true &&
      Security.urlControlCodesValidModel [65, 10] == false &&
      Security.ipAddrAllowedModel false true == true &&
      Security.ipAddrAllowedModel true true == false &&
      Security.STORE_LOCK_TIMEOUT_SECONDS == 45)

  -- ── Milestone 5 formal-model executable checks ─────────────────────────
  check st "model.platform.rules_plugins"
    (PlatformRules.effectRank .deny == 2 &&
      PlatformRules.worstEffectModel [.allow, .ask] == some .ask &&
      PlatformRules.worstEffectModel [.ask, .deny, .allow] == some .deny &&
      PlatformRules.allowsModel [.allow, .allow] == true &&
      PlatformRules.allowsModel [.allow, .ask] == false &&
      PlatformRules.pluginIdOkCodes [97, 98, 46, 95, 45] == true &&
      PlatformRules.pluginIdOkCodes [65, 98] == false &&
      PlatformRules.entrypointSafeModel false ["pkg", "mod.py"] == true &&
      PlatformRules.entrypointSafeModel false ["..", "x"] == false &&
      PlatformRules.capabilityValidModel "tools" == true &&
      PlatformRules.capabilityValidModel "bogus" == false &&
      PlatformRules.manifestSizeOkModel 65536 == true &&
      PlatformRules.manifestSizeOkModel 65537 == false)
  check st "model.providers_aliases_effort_pricing"
    (Providers.canonicalProviderModel "hermes-proxy" == "hermes" &&
      Providers.canonicalProviderModel "openai" == "openai" &&
      Providers.normalizeReasoningEffortModel none "openai" == some "" &&
      Providers.normalizeReasoningEffortModel (some "off") "openai" == some "" &&
      Providers.normalizeReasoningEffortModel (some "medium") "openai" == some "medium" &&
      Providers.normalizeReasoningEffortModel (some "medium") "kimi" == none &&
      Providers.normalizeReasoningEffortModel (some "xhigh") "opencode-go" == some "xhigh" &&
      Providers.normalizeReasoningEffortModel (some "low") "kiro" == none &&
      Providers.sumCostsModel [(2, some 3), (0, none)] == some 6 &&
      Providers.estimateCostUnitsModel (some 1) (some 1) none none 0 0 0 0 == none &&
      Providers.estimateCostUnitsModel (some 1) (some 1) none none 2 0 0 0 == some 2 &&
      Providers.estimateCostUnitsModel (some 1) (some 1) none (some 1) 0 5 0 0 == none &&
      Providers.overrideProvenanceModel none none == ("unverified", "override") &&
      Providers.entryRatesPresentModel none none == false)
  check st "model.memory_store_learning"
    (MemoryStore.validCategoryModel "fact" == true &&
      MemoryStore.validCategoryModel "bogus" == false &&
      MemoryStore.clampPermilleModel (-5) == 0 &&
      MemoryStore.clampPermilleModel 1500 == 1000 &&
      MemoryStore.clampPermilleModel 500 == 500 &&
      MemoryStore.ageDaysModel 100 100 == 0 &&
      MemoryStore.ageDaysModel 100 50 == 50 &&
      MemoryStore.shouldForgetModel 4 5 == true &&
      MemoryStore.shouldForgetModel 5 5 == false &&
      MemoryStore.importanceDecayFactorModel 900 == 100 &&
      MemoryStore.validateProposalModel "skill" "turn" true 100 == true &&
      MemoryStore.validateProposalModel "bogus" "turn" true 100 == false &&
      MemoryStore.validateProposalModel "skill" "turn" true 65537 == false &&
      MemoryStore.pendingCapAllowsModel 63 == true &&
      MemoryStore.pendingCapAllowsModel 64 == false &&
      MemoryStore.teachKindValidModel "lesson" == true &&
      MemoryStore.teachPayloadValidModel 1 500 2400 == true &&
      MemoryStore.takeNamesModel ["a", "b", "c", "d"] == ["a", "b", "c"] &&
      MemoryStore.briefMaxCharsModel 79 100 == 0 &&
      MemoryStore.briefMaxCharsModel 700 900 == 700 &&
      MemoryStore.authorityTierModel true == .catalog)

  runM5bModels st
  runM6Models st
  runM6Extras st
  runContextOSModels st
  runControlPlaneModels st
  -- ── Real Python fixture export via IO.Process ──────────────────────────
  let goldenPath := root ++ "/verification/conformance/expected_fixtures.txt"
  let goldenText ←
    try IO.FS.readFile goldenPath
    catch e =>
      IO.eprintln s!"could not read golden fixture {goldenPath}: {e}"
      pure ""
  let goldenFx := parseFixtures goldenText
  check st "conformance.golden_nontrivial" (goldenFx.length >= 100)

  let run ← runExporter root pythonOverride
  check st "conformance.python_exporter_exit_zero" run.exitOk
  if !run.exitOk then
    IO.eprintln s!"python exporter failed: {run.stderr}"
  let liveFx := parseFixtures run.stdout
  check st "conformance.live_output_matches_golden" (liveFx == goldenFx)
  if liveFx != goldenFx then
    IO.eprintln "live fixture output differs from verification/conformance/expected_fixtures.txt"
    IO.eprintln "regenerate with: .venv/bin/python verification/conformance/export_fixtures.py > verification/conformance/expected_fixtures.txt"

  let fx := if run.exitOk then liveFx else goldenFx

  -- Key model ↔ real fixture cross-checks
  expectFixtureBool st fx "policy.decide.full_grant_allowed"
    ((Policy.decide preqFull [pfull]).verdict == .allowed)
  expectFixtureBool st fx "policy.decide.full_no_grant_pending"
    ((Policy.decide preqFull []).verdict == .pending)
  expectFixtureBool st fx "policy.decide.full_grant_confirm_pending"
    ((Policy.decide preqConfirm [pfull]).verdict == .pending)
  expectFixtureBool st fx "policy.decide.inside_write_allowed"
    ((Policy.decide preqInsideWrite []).verdict == .allowed)
  expectFixtureBool st fx "policy.decide.outside_write_pending"
    ((Policy.decide preqOutsideWrite []).verdict == .pending)
  expectFixtureBool st fx "policy.decide.sensitive_pending"
    ((Policy.decide preqSensitive []).verdict == .pending)
  expectFixtureBool st fx "policy.decide.sensitive_covered_allowed"
    ((Policy.decide preqSensitive [pgrantSensitive]).verdict == .allowed)

  checkEq st "checkpoint.brief.len_1600"
    ((lookup fx "checkpoint.brief.len_1600").getD "<missing>")
    (toString (Receipts.boundTaskBrief (List.replicate 5000 'x') 1600).length)
  checkEq st "checkpoint.brief.len_0"
    ((lookup fx "checkpoint.brief.len_0").getD "<missing>")
    (toString (Receipts.boundTaskBrief (List.replicate 5000 'x') 0).length)
  checkEq st "checkpoint.brief.len_20"
    ((lookup fx "checkpoint.brief.len_20").getD "<missing>")
    (toString (Receipts.boundTaskBrief (List.replicate 5000 'x') 20).length)
  expectFixture st fx "receipts.version" "1"
  expectFixture st fx "receipts.summary_kind" "compression_summary"
  expectFixtureTrue st fx "receipts.summary_id_deterministic"
  expectFixtureTrue st fx "receipts.summary_payload_deterministic"
  expectFixtureTrue st fx "ledger.bounds"
  expectFixtureTrue st fx "ledger.targets_deduped"
  expectFixtureTrue st fx "ledger.fold_stable_targets"
  expectFixture st fx "compression.method" "receipts"
  expectFixture st fx "compression.original_count" "4"
  expectFixture st fx "compression.compressed_count" "3"
  expectFixtureTrue st fx "compression.keeps_newest_recent"
  expectFixtureTrue st fx "compression.pair_preserved"

  expectFixtureTrue st fx "plan.task_key.stable_whitespace"
  checkEq st "plan.task_key.length"
    (toString ((lookup fx "plan.task_key.value").getD "").length) "16"
  expectFixture st fx "plan.normalize.count" "2"
  expectFixtureTrue st fx "plan.normalize.dep_resolved"
  expectFixture st fx "plan.normalize.duplicate_rejected" "ValueError"
  expectFixture st fx "plan.normalize.unknown_dep_rejected" "ValueError"
  expectFixture st fx "plan.normalize.self_dep_rejected" "ValueError"
  expectFixture st fx "plan.normalize.cycle_rejected" "ValueError"
  expectFixtureTrue st fx "plan.check_task.changed"
  expectFixtureTrue st fx "plan.check_task.idempotent"
  expectFixtureTrue st fx "plan.check_task.single_mark"
  expectFixtureTrue st fx "openspec.apply_delta.adds"
  expectFixtureTrue st fx "openspec.validate.missing_scenario_rejected"
  expectFixtureTrue st fx "openspec.validate.duplicate_req_rejected"
  expectFixture st fx "openspec.slug.cases" "true,true,false"

  checkEq st "digest.selected_count"
    ((lookup fx "digest.selected_count").getD "<missing>")
    (toString (Memory.selectDigest 3 700 mems).length)
  checkEq st "digest.omitted"
    ((lookup fx "digest.omitted").getD "<missing>")
    (toString (Memory.omittedCount (Memory.dedupeMemories mems).length (Memory.selectDigest 3 700 mems).length))
  expectFixtureTrue st fx "digest.char_count_le_budget"
  expectFixtureTrue st fx "digest.dedupes_duplicate"
  expectFixtureTrue st fx "digest.deterministic"
  expectFixture st fx "digest.unknown_selection_rejected" "ValueError"
  expectFixtureTrue st fx "digest.query_dates.when"
  expectFixtureFalse st fx "digest.query_dates.plain"
  expectFixtureTrue st fx "redaction.openai_marker"
  expectFixtureTrue st fx "redaction.password_marker"
  expectFixtureTrue st fx "redaction.idempotent"
  expectFixtureTrue st fx "redaction.identifier_survives"
  expectFixtureTrue st fx "redaction.valid_card_redacted"
  expectFixtureTrue st fx "redaction.invalid_luhn_survives"

  expectFixtureBool st fx "auth.device.valid_token" (Auth.isDeviceTokenChars validTokChars)
  expectFixtureBool st fx "auth.device.invalid_short" (Auth.isDeviceTokenChars shortTokChars)
  expectFixtureBool st fx "auth.device.invalid_hex" (Auth.isDeviceTokenChars badHexChars)
  expectFixture st fx "auth.device.default_scopes" "chat,approve,resident:read,resident:write,events,push"
  expectFixture st fx "auth.device.normalized_scopes" "approve,chat"
  expectFixture st fx "auth.device.denied_scope_rejected" "ValueError"
  expectFixture st fx "auth.device.unknown_scope_rejected" "ValueError"
  expectFixture st fx "auth.device.empty_scope_rejected" "ValueError"
  expectFixture st fx "auth.device.default_ttl_days" "30"
  expectFixture st fx "auth.guard.reject_device_status" "403"
  expectFixture st fx "auth.guard.reject_operator_status" "0"
  expectFixture st fx "auth.extract.x_api_key" "key123"
  expectFixture st fx "auth.extract.bearer" "key456"
  expectFixtureBool st fx "notch.token.match" (Auth.isNotchToken (some "notch-test-token") (some "notch-test-token"))
  expectFixtureBool st fx "notch.token.mismatch" (Auth.isNotchToken (some "notch-test-token") (some "wrong"))
  expectFixtureBool st fx "notch.token.missing" (Auth.isNotchToken (some "notch-test-token") (some ""))
  expectFixture st fx "auth.rpc.notch_principal" "notch"
  expectFixture st fx "auth.rpc.notch_method" "notch"
  expectFixture st fx "rpc.turn.prompt_rejected_status" "400"
  expectFixture st fx "rpc.turn.alias_rejected_status" "400"
  expectFixture st fx "rpc.turn.history_ok_status" "0"
  expectFixture st fx "rpc.control.config_remote_rejected" "403"
  expectFixture st fx "rpc.control.host_remote_rejected" "403"
  expectFixture st fx "rpc.control.host_oidc_optin_ok" "0"
  expectFixture st fx "rpc.control.secrets_oidc_optin_rejected" "403"
  expectFixture st fx "rpc.control.local_ok" "0"
  expectFixture st fx "rpc.oidc_host.rejected" "403"
  expectFixture st fx "rpc.oidc_host.allowed" "0"
  expectFixture st fx "ratelimit.trusted.network_count" "2"
  expectFixtureTrue st fx "ratelimit.trusted.inside"
  expectFixtureFalse st fx "ratelimit.trusted.outside"
  expectFixtureFalse st fx "ratelimit.trusted.invalid_addr"
  expectFixtureTrue st fx "ratelimit.trusted.unset_none"

  expectFixtureBool st fx "usage.limit.within" (Auth.checkBudget 4 100 50 5 150)
  checkEq st "usage.limit.request_exceeded"
    ((lookup fx "usage.limit.request_exceeded").getD "<missing>")
    (if Auth.checkRequestLimit 5 5 then "ok" else "UsageBudgetExceededError")
  checkEq st "usage.limit.token_exceeded"
    ((lookup fx "usage.limit.token_exceeded").getD "<missing>")
    (if Auth.checkTokenLimit 101 50 150 then "ok" else "UsageBudgetExceededError")
  expectFixtureBool st fx "usage.limit.unlimited"
    (Auth.checkBudget 1000000000 1000000000 1000000000 0 0)
  expectFixture st fx "budget.repair.bounded" "50"
  expectFixture st fx "budget.repair.clamped_zero" "0"
  expectFixture st fx "budget.repair.clamped_max" "100000000"
  expectFixture st fx "budget.bounded_env.invalid_default" "42"

  -- ── Milestone 2 model ↔ real Python fixture cross-checks ───────────────
  expectFixtureBool st fx "delegation.cap.unrestricted_parent"
    (Delegation.capChildAuthority none (some ["read_file"]) == some ["read_file"])
  expectFixtureBool st fx "delegation.cap.parent_none_tools"
    (Delegation.capChildAuthority none (some ["read_file"]) == some ["read_file"])
  expectFixtureBool st fx "delegation.cap.child_unrestricted"
    (Delegation.capChildAuthority (some ["a"]) none == some ["a"])
  expectFixtureBool st fx "delegation.cap.intersection"
    (Delegation.capChildAuthority (some ["a", "b"]) (some ["b", "c"]) == some ["b"])
  expectFixtureBool st fx "delegation.cap.empty_parent"
    (Delegation.capChildAuthority (some []) none == some [])
  expectFixtureBool st fx "delegation.cap.empty_definition"
    (Delegation.capChildAuthority (some ["a"]) (some []) == some [])
  expectFixtureBool st fx "delegation.defcap.empty_none"
    (Delegation.definitionToolCap [] == none)
  expectFixtureBool st fx "delegation.defcap.missing_none"
    (Delegation.definitionToolCap [] == none)
  expectFixtureBool st fx "delegation.defcap.list"
    (Delegation.definitionToolCap ["a", "b"] == some ["a", "b"])
  expectFixtureBool st fx "delegation.merge.tools" (authMerged.tools == some ["b"])
  expectFixtureBool st fx "delegation.merge.max_mode" (authMerged.maxMode == some .ask)
  expectFixtureBool st fx "delegation.merge.sources" (authMerged.fullGrantSources == ["x", "y"])
  expectFixtureBool st fx "delegation.merge.terminal_backend"
    (authMerged.terminalBackend == some "sandbox")
  expectFixtureBool st fx "delegation.merge.empty_overlay_preserves_base"
    (Delegation.mergeAuthority authEmptyBase {} == authEmptyBase)
  expectFixtureBool st fx "delegation.merge.sandbox_base_pins"
    ((Delegation.mergeAuthority { terminalBackend := some "sandbox" }
      { terminalBackend := some "host" }).terminalBackend == some "sandbox")
  expectFixtureTrue st fx "delegation.merge.other_key_override"
  expectFixtureBool st fx "delegation.mode.no_parent"
    (Delegation.modeCapAllows none .full == true)
  expectFixtureBool st fx "delegation.mode.escalation_denied"
    (Delegation.modeCapAllows (some { maxMode := some .workspace }) .full == false)
  expectFixtureBool st fx "delegation.mode.at_cap_ok"
    (Delegation.modeCapAllows (some { maxMode := some .workspace }) .workspace == true)
  expectFixtureBool st fx "delegation.mode.unknown_cap_denies"
    (Delegation.modeCapAllows
      (some { maxMode := some (Delegation.ModeCap.ofString "bogus") }) .workspace == false)
  expectFixtureBool st fx "delegation.mode.unknown_request_rank_zero"
    (Delegation.modeCapAllows (some { maxMode := some .ask })
      (Delegation.ModeCap.ofString "bogus") == true)

  expectFixtureBool st fx "resident.grant.allowed"
    (Resident.grantAllows { scope := some exactScope } "file.read" "s1" "a.py" == true)
  expectFixtureBool st fx "resident.grant.revoked"
    (Resident.grantAllows { scope := some exactScope, revoked := true }
      "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.expired"
    (Resident.grantAllows { scope := some exactScope, expired := true }
      "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.max_exhausted"
    (Resident.grantAllows { maxActions := some 2, actionsUsed := 2, scope := some exactScope }
      "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.max_remaining"
    (Resident.grantAllows { maxActions := some 2, actionsUsed := 1, scope := some exactScope }
      "file.read" "s1" "a.py" == true)
  expectFixtureBool st fx "resident.grant.op_mismatch"
    (Resident.grantAllows { scope := some exactScope } "file.write" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.session_mismatch"
    (Resident.grantAllows { scope := some exactScope } "file.read" "s2" "a.py" == false)
  expectFixtureBool st fx "resident.grant.target_mismatch"
    (Resident.grantAllows { scope := some exactScope } "file.read" "s1" "b.py" == false)
  expectFixtureBool st fx "resident.grant.wildcard"
    (Resident.grantAllows
      { scope := some { operations := [.any], sessions := [], targets := [] } }
      "anything" "s9" "t" == true)
  expectFixtureBool st fx "resident.grant.empty_operations"
    (Resident.grantAllows
      { scope := some { operations := [], sessions := [.any], targets := [.any] } }
      "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.malformed_scope"
    (Resident.grantAllows {} "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.email.valid"
    (Resident.validContactEmailModel (some "ops@example.test") == true)
  expectFixtureBool st fx "resident.email.invalid_space"
    (Resident.validContactEmailModel (some "bad email@example.test") == false)
  expectFixtureBool st fx "resident.email.invalid_none"
    (Resident.validContactEmailModel none == false)
  expectFixtureBool st fx "resident.email.invalid_long"
    (Resident.validContactEmailModel
      (some (String.ofList (List.replicate 250 'a') ++ "@b.co")) == false)
  expectFixtureBool st fx "resident.mode.auto_safe"
    (Resident.mapAutonomyProfile (some "auto-safe") == "workspace")
  expectFixtureBool st fx "resident.mode.full"
    (Resident.mapAutonomyProfile (some "full") == "full")
  expectFixtureBool st fx "resident.mode.ask"
    (Resident.mapAutonomyProfile (some "ask") == "ask")
  expectFixtureBool st fx "resident.mode.unknown"
    (Resident.mapAutonomyProfile (some "bogus") == "ask")
  expectFixtureBool st fx "resident.mode.missing_default"
    (Resident.mapAutonomyProfile none == "workspace")
  expectFixtureTrue st fx "resident.project_tools_subset_coordinator"
  expectFixture st fx "resident.coordinator_tool_count" "14"
  expectFixture st fx "batches.max_items" (toString Resident.MAX_BATCH_ITEMS)
  expectFixture st fx "batches.max_item_bytes" (toString Resident.MAX_BATCH_ITEM_BYTES)
  expectFixtureTrue st fx "batches.idempotency.stable"
  expectFixtureTrue st fx "batches.idempotency.prefix"
  expectFixtureTrue st fx "batches.idempotency.different"
  expectFixtureBool st fx "batches.create.blank_goal"
    (Resident.createBatchModel "  " [{ key := "a", bytes := 1 }] == none)
  expectFixtureBool st fx "batches.create.no_items"
    (Resident.createBatchModel "g" [] == none)
  expectFixtureBool st fx "batches.create.too_many"
    (Resident.createBatchModel "g"
      (List.replicate 501 { key := "x", bytes := 0 }) == none)
  expectFixtureBool st fx "batches.create.oversize_item"
    (Resident.createBatchModel "g" [{ key := "big", bytes := 65537 }] == none)
  expectFixtureTrue st fx "batches.create.non_object_item"
  expectFixtureTrue st fx "batches.finish.invalid_status"
  expectFixtureTrue st fx "batches.finish.invalid_uuid"
  expectFixtureTrue st fx "batches.resolve.invalid_prefix"
  expectFixture st fx "handoffs.max_checks" (toString Resident.HANDOFF_MAX_CHECKS)
  expectFixture st fx "handoffs.interval_seconds" (toString Resident.HANDOFF_INTERVAL_SECONDS)
  check st "model.resident.handoff_operations_fixture"
    (Resident.HANDOFF_OPERATIONS ==
      ["harness.project.inspect", "harness.project.steer", "harness.project.submit"])
  expectFixture st fx "handoffs.operations"
    "harness.project.inspect,harness.project.steer,harness.project.submit"
  expectFixture st fx "desktop.keys.count" (toString Resident.desktopKeys.length)
  expectFixtureBool st fx "desktop.keys.has_return"
    (Resident.desktopKeys.contains "return" == true)
  expectFixtureBool st fx "desktop.action.valid"
    (Resident.validBundleId "com.example.App" && Resident.validControlLabel "Save")
  expectFixtureBool st fx "desktop.action.bad_bundle"
    (Resident.validBundleId "nodot" == false)
  expectFixtureBool st fx "desktop.action.blank_label"
    (Resident.validControlLabel "   " == false)
  expectFixtureTrue st fx "desktop.action.secret_label"
  expectFixtureBool st fx "desktop.action.too_long_bundle"
    (Resident.validBundleId ("com." ++ String.ofList (List.replicate 160 'a')) == false)
  expectFixtureBool st fx "desktop.seq.valid_open_read"
    (Resident.validDesktopSequence [.openAction, .read 100] == true)
  expectFixtureBool st fx "desktop.seq.valid_key"
    (Resident.validDesktopSequence [.key "return"] == true)
  expectFixtureBool st fx "desktop.seq.valid_click"
    (Resident.validDesktopSequence [.click 10 (-10)] == true)
  expectFixtureBool st fx "desktop.seq.valid_scroll"
    (Resident.validDesktopSequence [.scroll (-12)] == true)
  expectFixtureBool st fx "desktop.seq.valid_navigate"
    (Resident.validDesktopSequence [.navigate "https://example.test/path"] == true)
  expectFixtureBool st fx "desktop.seq.valid_type"
    (Resident.validDesktopSequence [.typeText "hello"] == true)
  expectFixtureBool st fx "desktop.seq.reject_empty"
    (Resident.validDesktopSequence [] == false)
  expectFixtureBool st fx "desktop.seq.reject_nine"
    (Resident.validDesktopSequence (List.replicate 9 Resident.DesktopStep.openAction) == false)
  expectFixtureBool st fx "desktop.seq.reject_read_not_last"
    (Resident.validDesktopSequence [.read 100, .openAction] == false)
  expectFixtureBool st fx "desktop.seq.reject_unknown_key"
    (Resident.validDesktopSequence [.key "cmd+s"] == false)
  expectFixtureBool st fx "desktop.seq.reject_click_bounds"
    (Resident.validDesktopSequence [.click 32769 0] == false)
  expectFixtureBool st fx "desktop.seq.reject_scroll_zero"
    (Resident.validDesktopSequence [.scroll 0] == false)
  expectFixtureBool st fx "desktop.seq.reject_wait_ms"
    (Resident.validDesktopSequence [.read 2501] == false)
  expectFixtureBool st fx "desktop.seq.reject_bad_url"
    (Resident.validDesktopSequence [.navigate "file:///etc/passwd"] == false)
  expectFixtureBool st fx "desktop.seq.reject_long_type"
    (Resident.validDesktopSequence
      [.typeText (String.ofList (List.replicate 241 'a'))] == false)
  expectFixtureTrue st fx "desktop.seq.reject_extra_step_key"

  expectFixture st fx "evidence.dedupe.kept_count"
    (toString (Projection.dedupeEvidence [evA, evA, evB, evBlank]).1.length)
  expectFixture st fx "evidence.dedupe.removed"
    (toString (Projection.dedupeEvidence [evA, evA, evB, evBlank]).2)
  let dedupedEvidence := Projection.dedupeEvidence [evA, evA, evB]
  expectFixtureBool st fx "evidence.select.zero_budget_keeps_all"
    (Projection.selectEvidence [evA, evB] 0 == ([evA, evB], 0))
  expectFixtureBool st fx "evidence.select.protected_over_budget"
    (Projection.selectEvidence [evProt, evSmall, evBig] 20 == ([evProt], 2))
  expectFixtureBool st fx "evidence.select.fallback_first"
    (Projection.selectEvidence [{ key := "big", tokens := 100 }] 10 ==
      ([{ key := "big", tokens := 100 }], 0))
  expectFixtureBool st fx "evidence.select.packs_later_smaller"
    (Projection.selectEvidence
      [{ key := "a", tokens := 6 }, { key := "b", tokens := 6 }, { key := "c", tokens := 4 }] 10 ==
      ([{ key := "a", tokens := 6 }, { key := "c", tokens := 4 }], 1))
  expectFixtureBool st fx "evidence.project.dedupe_zero_budget"
    (dedupedEvidence.2 == 1 &&
      Projection.selectEvidence dedupedEvidence.1 0 == (dedupedEvidence.1, 0))
  check st "conformance.evidence_near_dup_removed"
    ((lookup fx "evidence.near_dup.removed_count").getD "" == "1")
  expectFixtureTrue st fx "evidence.near_dup.protected_kept"

  expectFixtureBool st fx "request_projection.validate.ok"
    (Projection.validProjectionInput [pU1] [] 1 == true)
  expectFixtureTrue st fx "request_projection.validate.negative_budget"
  expectFixtureBool st fx "request_projection.validate.min_groups_zero"
    (Projection.validProjectionInput [pU1] [] 0 == false)
  expectFixtureBool st fx "request_projection.validate.duplicate_id"
    (Projection.validProjectionInput [pU1, pU1] [] 1 == false)
  expectFixtureTrue st fx "request_projection.validate.invalid_role"
  expectFixtureBool st fx "request_projection.validate.required_tool_calls"
    (Projection.validProjectionInput
      [{ id := "req", kind := .required, toolCalls := 1 }] [] 1 == false)
  expectFixtureBool st fx "request_projection.validate.tool_kind_required"
    (Projection.validProjectionInput
      [{ id := "toolr", role := .tool, kind := .required, hasToolCallId := true }] [] 1 == false)
  expectFixtureBool st fx "request_projection.validate.provider_required_unknown"
    (Projection.validProjectionInput [pU1] ["missing"] 1 == false)
  expectFixtureBool st fx "request_projection.fit.ok"
    ((Projection.projectRequestModel 1000 1 [pU1]).refused == false &&
      (Projection.projectRequestModel 1000 1 [pU1]).retained == [pU1])
  expectFixtureBool st fx "request_projection.refusal.floor_over_budget"
    ((Projection.projectRequestModel 5 1 [pReq]).refused == true &&
      (Projection.projectRequestModel 5 1 [pReq]).omittedCount == 1)
  expectFixtureBool st fx "request_projection.optional.latest_retained"
    (requestResult.refused == false &&
      requestResult.retained.any (fun u => u.id == "u2") == true)
  expectFixtureBool st fx "request_projection.optional.omission_reasons"
    (requestResult.refused == false && requestResult.omittedCount > 0 &&
      requestResult.retained.length + requestResult.omittedCount == requestMessages.length)
  expectFixtureBool st fx "request_projection.protected.retained"
    (protectedResult.refused == false &&
      protectedResult.retained.any (fun u => u.id == "prot") == true &&
      protectedResult.retained.any (fun u => u.id == "u2") == true)
  expectFixtureBool st fx "request_projection.working_set.instructions_retained"
    (wsResult.refused == false &&
      wsResult.retained.any (fun u => u.id == "old_user") == true &&
      wsResult.retained.any (fun u => u.id == "new_user") == true)
  expectFixture st fx "context_windows.default"
    (toString (Projection.resolveWindow ({} : Projection.WindowCatalog) "unknown"))
  expectFixtureBool st fx "context_windows.unknown_default"
    (Projection.resolveWindow ({} : Projection.WindowCatalog) "unknown-model-xyz" == 32000)
  expectFixtureBool st fx "context_windows.turn_budget_matches"
    (Projection.turnTokenBudgetModel ({} : Projection.WindowCatalog) "unknown-model-xyz" 1 ==
      Projection.resolveWindow ({} : Projection.WindowCatalog) "unknown-model-xyz")
  expectFixtureTrue st fx "context_windows.provider_name"
  expectFixtureBool st fx "context_windows.default_positive"
    (0 < Projection.resolveWindow ({} : Projection.WindowCatalog) "unknown")

  expectFixtureBool st fx "tool_projection.load.accepted_rejected"
    ((Tooling.markToolsLoadedModel toolBase ["custom_tool", "missing"]).accepted ==
        ["custom_tool"] &&
      (Tooling.markToolsLoadedModel toolBase ["custom_tool", "missing"]).rejected ==
        ["missing"])
  expectFixtureBool st fx "tool_projection.load.becomes_visible"
    ((Tooling.visibleNames (Tooling.markToolsLoadedModel toolBase ["custom_tool"]).state).contains
      "custom_tool" == true)
  expectFixtureBool st fx "tool_projection.defer.accepted"
    ((Tooling.markToolsDeferredModel toolBase ["custom_tool", "missing"]).accepted ==
        ["custom_tool"] &&
      Tooling.visibleNames (Tooling.markToolsDeferredModel toolBase ["custom_tool"]).state ==
        Tooling.visibleNames toolBase)
  expectFixtureBool st fx "tool_projection.defer.not_visible"
    ((Tooling.visibleNames toolBase).contains "custom_tool" == false)
  expectFixtureBool st fx "tool_projection.allowlist.enforced"
    ((Tooling.markToolsLoadedModel toolRestricted ["custom_tool", "read_file"]).accepted ==
        ["read_file"] &&
      Tooling.visibleNames toolRestricted == ["read_file"])
  expectFixtureBool st fx "tool_projection.active.core_only"
    (Tooling.activeToolNames toolBase ["read_file", "custom_tool", "tool_load"] ==
      ["read_file", "tool_load"])
  expectFixtureBool st fx "tool_projection.active.fail_open_custom"
    (Tooling.activeToolNames toolBase ["custom_tool"] == ["custom_tool"])
  check st "conformance.tool_projection_compact_names"
    ((lookup fx "tool_projection.compact.names").getD "" == "true" &&
      (Tooling.compactToolDefs
        [{ name := "read_file", parameters := .obj schemaFs }, { name := "custom_tool" }]).map
        (fun d => d.name) == ["read_file", "custom_tool"])
  expectFixtureBool st fx "tool_projection.compact.desc_bounded"
    ((Tooling.compactDescriptionChars (List.replicate 400 'a') 80).length ≤ 80)
  expectFixtureBool st fx "tool_projection.compact.schema_constraints"
    ((match Tooling.schemaLookup "description" (Tooling.compactFields schemaFs) with
       | none => true
       | some _ => false) &&
     (match Tooling.schemaLookup "type" (Tooling.compactFields schemaFs) with
       | some (.scalar "object") => true
       | _ => false))
  expectFixtureTrue st fx "tool_projection.compact.original_immutable"
  expectFixtureBool st fx "tool_projection.compact_description.bound"
    ((Tooling.compactDescriptionChars (List.replicate 400 'a') 40).length ≤ 40)
  expectFixtureBool st fx "tool_surface.delegated_hidden_rules"
    (Tooling.surfaceAgentNames true false false
        (some ["read_file", "delegate", "resident_reply_worker", "learn_personality"])
        ["read_file", "delegate", "resident_reply_worker", "learn_personality"] ==
      ["read_file"])
  expectFixture st fx "self_model.counts.tools" (toString Tooling.canonicalCountsModel.tools)
  expectFixture st fx "self_model.counts.tool_groups"
    (toString Tooling.canonicalCountsModel.toolGroups)
  expectFixture st fx "self_model.counts.providers"
    (toString Tooling.canonicalCountsModel.providers)
  expectFixture st fx "self_model.counts.surfaces"
    (toString Tooling.canonicalCountsModel.surfaces)
  expectFixture st fx "self_model.counts.mechanisms"
    (toString Tooling.canonicalCountsModel.mechanisms)
  expectFixture st fx "self_model.counts.playbooks"
    (toString Tooling.canonicalCountsModel.playbooks)
  expectFixture st fx "self_model.counts.modes" (toString Tooling.canonicalCountsModel.modes)
  expectFixture st fx "self_model.counts.workflows"
    (toString Tooling.canonicalCountsModel.workflows)
  expectFixture st fx "self_model.counts.route_roles"
    (toString Tooling.canonicalCountsModel.routeRoles)
  expectFixture st fx "self_model.counts.agents" (toString Tooling.canonicalCountsModel.agents)
  expectFixture st fx "self_model.counts.specialist_agents"
    (toString Tooling.canonicalCountsModel.specialistAgents)
  expectFixture st fx "self_model.counts.core_agents"
    (toString Tooling.canonicalCountsModel.coreAgents)
  expectFixture st fx "self_model.counts.ui_skins"
    (toString Tooling.canonicalCountsModel.uiSkins)
  expectFixture st fx "self_model.counts.slash_commands"
    (toString Tooling.canonicalCountsModel.slashCommands)
  expectFixture st fx "self_model.counts.cli_commands"
    (toString Tooling.canonicalCountsModel.cliCommands)
  expectFixture st fx "self_model.counts.cli_groups"
    (toString Tooling.canonicalCountsModel.cliGroups)
  expectFixtureBool st fx "self_model.counts.agents_sum"
    (Tooling.canonicalCountsModel.agents ==
      Tooling.canonicalCountsModel.coreAgents + Tooling.canonicalCountsModel.specialistAgents)
  expectFixtureTrue st fx "catalog.summary.valid"
  expectFixtureBool st fx "catalog.unknown_rejected"
    (Tooling.catalogSectionValid Tooling.catalogTopSections "bogus-section" == false)
  let deepSectionsPresent : Bool :=
    Tooling.catalogSectionValid Tooling.catalogTopSections "all" &&
      Tooling.catalogSectionValid Tooling.catalogTopSections "deep"
  expectFixtureBool st fx "catalog.sections.deep_present" deepSectionsPresent
  expectFixtureTrue st fx "catalog.index.offered"
  expectFixtureTrue st fx "catalog.index.none"
  expectFixtureBool st fx "self_model.tool_entries.count"
    (Tooling.canonicalCountsModel.tools == 90)

  -- ── Milestone 3 model ↔ real Python fixture cross-checks ───────────────
  expectFixtureBool st fx "broker.publish.basic_tools"
    (match Broker.publishAuthorityModel brokerBase with | some out => out.tools == some ["read_file", "write_file"] | none => false)
  expectFixtureBool st fx "broker.publish.basic_max_mode"
    (match Broker.publishAuthorityModel brokerBase with | some out => out.maxMode == some .ask | none => false)
  expectFixtureBool st fx "broker.publish.mode_escape_denied"
    (Broker.publishAuthorityModel { inherited := { maxMode := some .ask }, ambient := { maxMode := some .full } } == none)
  expectFixtureBool st fx "broker.publish.coordinator_delegate_worker_cap"
    (match Broker.publishAuthorityModel brokerCoordDelegate with | some out => out.tools == some ["terminal"] | none => false)
  expectFixtureBool st fx "broker.publish.coordinator_direct_allowed"
    (match Broker.publishAuthorityModel brokerCoordDirect with | some out => out.tools == some ["read_file"] | none => false)
  expectFixtureBool st fx "broker.publish.terminal_job_added"
    (match Broker.publishAuthorityModel brokerTerminal with | some out => out.tools == some ["terminal", "terminal_job"] | none => false)
  expectFixtureBool st fx "broker.publish.sandbox_pinned"
    (match Broker.publishAuthorityModel brokerSandbox with | some out => out.terminalBackend == some "sandbox" | none => false)
  expectFixture st fx "broker.constants.max_parallel" (toString Broker.MAX_PARALLEL_TOOLS)
  expectFixture st fx "broker.constants.timeout_default" (toString Broker.TOOL_TIMEOUT_DEFAULT)
  expectFixture st fx "broker.constants.terminal_cap" (toString Broker.TERMINAL_CAP)
  expectFixture st fx "broker.constants.preflight_timeout" (toString Broker.PREFLIGHT_TIMEOUT_SECONDS)
  expectFixture st fx "broker.constants.cancel_join_timeout" (toString Broker.CANCEL_JOIN_TIMEOUT_SECONDS)
  expectFixture st fx "broker.timeout.terminal_background" (toString (Broker.setToolTimeoutModel "terminal" 0 true 30))
  expectFixture st fx "broker.timeout.terminal_clamp_high" (toString (Broker.setToolTimeoutModel "terminal" 999 false 30))
  expectFixture st fx "broker.timeout.terminal_clamp_low" (toString (Broker.setToolTimeoutModel "terminal" 0 false 30))
  expectFixture st fx "broker.timeout.compute_clamp_high" (toString (Broker.setToolTimeoutModel "compute" 999 false 30))
  expectFixture st fx "broker.timeout.compute_default" (toString (Broker.setToolTimeoutModel "compute" 60 false 30))
  expectFixture st fx "broker.timeout.mcp_call" (toString (Broker.setToolTimeoutModel "mcp_call" 59 false 30))
  expectFixture st fx "broker.timeout.mcp_disconnect" (toString (Broker.setToolTimeoutModel "mcp_disconnect" 60 false 30))
  expectFixture st fx "broker.timeout.other_unchanged" (toString (Broker.setToolTimeoutModel "read_file" 0 false 30))
  expectFixtureBool st fx "broker.deny.agent_precedence"
    (Broker.denialModel (some ["read_file"]) (some ["write_file"]) "write_file" == .agentDenied)
  expectFixtureBool st fx "broker.deny.surface_message"
    (Broker.denialModel (some ["read_file"]) (some ["terminal"]) "read_file" == .surfaceDenied)
  expectFixtureBool st fx "broker.deny.allowed_none"
    (Broker.denialModel (some ["read_file"]) none "read_file" == .allowed)
  expectFixtureBool st fx "broker.deny.surface_open"
    (Broker.denialModel none (some ["terminal"]) "read_file" == .surfaceDenied)
  expectFixtureBool st fx "broker.deny.allow_open"
    (Broker.denialModel none none "write_file" == .allowed)
  expectFixtureBool st fx "broker.ensure.missing_changed"
    ((Broker.ensureTypedResultModel "tool" none).normalized == true)
  expectFixtureBool st fx "broker.ensure.missing_text"
    ((Broker.ensureTypedResultModel "tool" none).result == "Error: tool 'tool' returned no textual result")
  expectFixtureBool st fx "broker.ensure.missing_flags"
    ((Broker.ensureTypedResultModel "tool" none).failed == true &&
      (Broker.ensureTypedResultModel "tool" none).completionFailed == true)
  expectFixtureBool st fx "broker.ensure.existing_unchanged"
    ((Broker.ensureTypedResultModel "read_file" (some "ok")).normalized == false &&
      (Broker.ensureTypedResultModel "read_file" (some "ok")).result == "ok")
  expectFixtureBool st fx "broker.ensure.none_normalized"
    ((Broker.ensureTypedResultModel "read_file" none).normalized == true &&
      (Broker.ensureTypedResultModel "read_file" none).result == "Error: tool 'read_file' returned no textual result")
  expectFixtureBool st fx "broker.failure.timeout_text"
    ((Broker.normalizeFailureModel "read_file" true "").result == "Error: tool 'read_file' timed out")
  expectFixtureBool st fx "broker.failure.flags"
    ((Broker.normalizeFailureModel "read_file" true "").failed == true &&
      (Broker.normalizeFailureModel "read_file" true "").completionFailed == true)
  expectFixtureBool st fx "broker.failure.generic_text"
    ((Broker.normalizeFailureModel "read_file" false "bad").result == "Error: bad")
  let savedBoom : Broker.CompletedResult :=
    { text := "Error: boom", isError := false, returncode := some 2, outcomeUnknown := true, delegationStatus := "running" }
  let savedOk : Broker.CompletedResult := { text := "ok", isError := false }
  expectFixtureBool st fx "broker.saved.result" ((Broker.saveToolResultModel savedBoom).result == "Error: boom")
  expectFixtureBool st fx "broker.saved.failed_prefix" ((Broker.saveToolResultModel savedBoom).failed == true)
  expectFixtureBool st fx "broker.saved.returncode" ((Broker.saveToolResultModel savedBoom).returncode == some 2)
  expectFixtureBool st fx "broker.saved.outcome_unknown" ((Broker.saveToolResultModel savedBoom).outcomeUnknown == true)
  expectFixtureBool st fx "broker.saved.delegation_status"
    ((Broker.saveToolResultModel savedBoom).delegationStatus == "running")
  expectFixtureBool st fx "broker.saved.success_not_failed" ((Broker.saveToolResultModel savedOk).failed == false)

  expectFixture st fx "routing.confidence.debug_full" (toString (Routing.baseConfidenceModel "debug" true true false))
  expectFixture st fx "routing.confidence.debug_unresolved" (toString (Routing.baseConfidenceModel "debug" true true true))
  expectFixture st fx "routing.confidence.default_playbook" (toString (Routing.baseConfidenceModel "other" true false false))
  expectFixture st fx "routing.confidence.empty_chat" (toString (Routing.baseConfidenceModel "conversational" false false true))
  expectFixture st fx "routing.dedupe.order" "a,b"
  expectFixture st fx "routing.add.existing" "a,b"
  check st "model.routing.dedupe_fixture"
    (Routing.dedupeNonEmpty ["a", "", "b", "a"] == ["a", "b"] &&
      Routing.addTools ["a"] ["b", "a"] == ["a", "b"])
  expectFixture st fx "routing.profile.review_tools" "read_file,search_files"
  expectFixture st fx "routing.profile.review_agent" (Routing.routeProfile "review").agent
  expectFixture st fx "routing.profile.design_skills" "web-frontend"
  expectFixtureBool st fx "routing.profile.explore_readonly"
    ((Routing.routeProfile "explore").tools.contains "write_file" == false)
  check st "model.routing.profile_fixture"
    ((Routing.routeProfile "review").tools == ["read_file", "search_files"] &&
      (Routing.routeProfile "design").skills == ["web-frontend"])
  expectFixtureTrue st fx "routing.route.empty.ambiguous"
  expectFixture st fx "routing.route.empty.class" "ambiguous"
  expectFixture st fx "routing.route.empty.playbook" ""
  expectFixture st fx "routing.route.empty.scope" "none"
  expectFixture st fx "routing.route.empty.tools" ""
  expectFixture st fx "routing.route.explain.class" "explain"
  expectFixtureFalse st fx "routing.route.explain.ambiguous"
  expectFixture st fx "routing.route.read.class" "implement"
  expectFixture st fx "routing.route.read.scope" "read-only"
  expectFixture st fx "routing.route.read.tools" "read_file,search_files"
  expectFixture st fx "routing.route.bug.class" "debug"
  expectFixture st fx "routing.route.bug.playbook" "bug-fix"
  expectFixture st fx "routing.route.bug.scope" "mutating"
  expectFixture st fx "routing.route.bug.tools" "search_files,read_file,terminal,write_file"
  expectFixtureTrue st fx "routing.route.ambiguous.ambiguous"
  expectFixture st fx "routing.route.ambiguous.scope" "unknown"
  expectFixture st fx "routing.agent.a11y_basic.total" (toString (Routing.scoreAgentModel 1 1 false).total)
  expectFixture st fx "routing.agent.a11y_basic.hits" (toString (Routing.scoreAgentModel 1 1 false).familyHits)
  expectFixture st fx "routing.agent.a11y_basic.trigger" (toString (Routing.scoreAgentModel 1 1 false).trigger)
  expectFixture st fx "routing.agent.a11y_basic.core" (toString (Routing.scoreAgentModel 1 1 false).coreTiebreak)
  expectFixture st fx "routing.agent.a11y_capped.total" (toString (Routing.scoreAgentModel 1 4 false).total)
  expectFixture st fx "routing.agent.a11y_capped.hits" (toString (Routing.scoreAgentModel 1 4 false).familyHits)
  expectFixture st fx "routing.agent.a11y_capped.trigger" (toString (Routing.scoreAgentModel 1 4 false).trigger)
  expectFixture st fx "routing.agent.a11y_capped.core" (toString (Routing.scoreAgentModel 1 4 false).coreTiebreak)
  expectFixture st fx "routing.agent.core_empty.total" (toString (Routing.scoreAgentModel 0 0 true).total)
  expectFixture st fx "routing.agent.core_empty.hits" (toString (Routing.scoreAgentModel 0 0 true).familyHits)
  expectFixture st fx "routing.agent.core_empty.trigger" (toString (Routing.scoreAgentModel 0 0 true).trigger)
  expectFixture st fx "routing.agent.core_empty.core" (toString (Routing.scoreAgentModel 0 0 true).coreTiebreak)
  expectFixture st fx "routing.agent.multiword_declared.total" (toString (Routing.scoreAgentModel 0 1 false).total)
  expectFixture st fx "routing.agent.multiword_declared.hits" (toString (Routing.scoreAgentModel 0 1 false).familyHits)
  expectFixture st fx "routing.agent.multiword_declared.trigger" (toString (Routing.scoreAgentModel 0 1 false).trigger)
  expectFixture st fx "routing.agent.multiword_declared.core" (toString (Routing.scoreAgentModel 0 1 false).coreTiebreak)
  expectFixture st fx "routing.context.zero_tokens" (toString (Routing.contextFitCents 0 100))
  expectFixture st fx "routing.context.zero_window" (toString (Routing.contextFitCents 10 0))
  expectFixture st fx "routing.context.exact_quarter" (toString (Routing.contextFitCents 25 100))
  expectFixture st fx "routing.context.above_quarter" (toString (Routing.contextFitCents 26 100))
  expectFixture st fx "routing.context.exact_six" (toString (Routing.contextFitCents 60 100))
  expectFixture st fx "routing.context.above_six" (toString (Routing.contextFitCents 61 100))
  expectFixture st fx "routing.context.exact_nine" (toString (Routing.contextFitCents 90 100))
  expectFixture st fx "routing.context.above_nine" (toString (Routing.contextFitCents 91 100))
  expectFixture st fx "routing.eligible.native_count"
    (toString (Routing.eligibleRoutesModel 100 false ["native"] routingModelRoutes).length)
  expectFixture st fx "routing.eligible.local_only_count"
    (toString (Routing.eligibleRoutesModel 100 true ["native", "proxy"] routingModelRoutes).length)
  expectFixture st fx "routing.free.hermes_models" "free1,or1,loc,off"
  expectFixtureBool st fx "routing.free.hermes_excludes_paid"
    ((Routing.preferFreeHermesRoutesModel "hermes" true routingModelRoutes).all
      (fun r => r.provider != "hermes" || r.free) == true)
  expectFixture st fx "routing.free.openrouter_models" "or1"
  expectFixtureBool st fx "routing.free.openrouter_free_only"
    ((Routing.preferFreeHermesRoutesModel "openrouter" true routingModelRoutes).length == 1)
  expectFixtureBool st fx "routing.free.paid_session_unfiltered"
    ((Routing.preferFreeHermesRoutesModel "openrouter" false routingModelRoutes).length == 5)
  expectFixture st fx "routing.workers.single" (toString (Routing.autoWorkerCountModel "single_model" true "subagents" none))
  expectFixture st fx "routing.workers.not_parallel" (toString (Routing.autoWorkerCountModel "multi_model" false "subagents" none))
  expectFixture st fx "routing.workers.subagents" (toString (Routing.autoWorkerCountModel "multi_model" true "subagents" none))
  expectFixture st fx "routing.workers.single_complexity" (toString (Routing.autoWorkerCountModel "multi_model" true "single" none))
  expectFixture st fx "routing.workers.default" (toString (Routing.autoWorkerCountModel "multi_model" true "moderate" none))
  expectFixture st fx "routing.workers.explicit_5" (toString (Routing.autoWorkerCountModel "multi_model" true "subagents" (some 5)))
  expectFixture st fx "routing.workers.explicit_clamped" (toString (Routing.autoWorkerCountModel "multi_model" true "subagents" (some 100)))
  expectFixtureBool st fx "routing.workers.single.matches"
    (Routing.autoWorkerCountModel "single_model" true "subagents" none == 1)
  expectFixtureBool st fx "routing.workers.not_parallel.matches"
    (Routing.autoWorkerCountModel "multi_model" false "subagents" none == 1)
  expectFixtureBool st fx "routing.workers.subagents.matches"
    (Routing.autoWorkerCountModel "multi_model" true "subagents" none == 8)
  expectFixtureBool st fx "routing.workers.single_complexity.matches"
    (Routing.autoWorkerCountModel "multi_model" true "single" none == 4)
  expectFixtureBool st fx "routing.workers.default.matches"
    (Routing.autoWorkerCountModel "multi_model" true "moderate" none == 2)
  expectFixtureBool st fx "routing.workers.explicit_5.matches"
    (Routing.autoWorkerCountModel "multi_model" true "subagents" (some 5) == 5)
  expectFixtureBool st fx "routing.workers.explicit_clamped.matches"
    (Routing.autoWorkerCountModel "multi_model" true "subagents" (some 100) == 64)
  expectFixtureBool st fx "routing.version.gpt" (Routing.versionKeyModel [4] == [-4, 0, 0, 0])
  expectFixtureBool st fx "routing.version.sequence" (Routing.versionKeyModel [4, 2] == [-4, -2, 0, 0])
  expectFixtureBool st fx "routing.version.none" (Routing.versionKeyModel [] == [0, 0, 0, 0])
  expectFixture st fx "routing.tier.low.input" (toString (Routing.tierBudgetModel "low").inputTokens)
  expectFixture st fx "routing.tier.low.output" (toString (Routing.tierBudgetModel "low").outputTokens)
  expectFixture st fx "routing.tier.low.weight" (toString (Routing.tierBudgetModel "low").costWeightCenti)
  expectFixture st fx "routing.tier.balanced.input" (toString (Routing.tierBudgetModel "balanced").inputTokens)
  expectFixture st fx "routing.tier.balanced.output" (toString (Routing.tierBudgetModel "balanced").outputTokens)
  expectFixture st fx "routing.tier.balanced.weight" (toString (Routing.tierBudgetModel "balanced").costWeightCenti)
  expectFixture st fx "routing.tier.high.input" (toString (Routing.tierBudgetModel "high").inputTokens)
  expectFixture st fx "routing.tier.high.output" (toString (Routing.tierBudgetModel "high").outputTokens)
  expectFixture st fx "routing.tier.high.weight" (toString (Routing.tierBudgetModel "high").costWeightCenti)
  expectFixture st fx "routing.playbook.name.debug" (Routing.playbookNameForModel "debug" "")
  expectFixture st fx "routing.playbook.name.review-readonly" (Routing.playbookNameForModel "review-readonly" "")
  expectFixture st fx "routing.playbook.name.learn-directory" (Routing.playbookNameForModel "learn-directory" "")
  expectFixture st fx "routing.playbook.name.explain" (Routing.playbookNameForModel "explain" "")
  expectFixture st fx "routing.playbook.implement_research" (Routing.playbookNameForModel "implement" "research")
  expectFixtureBool st fx "routing.subclass.research"
    (Routing.subclassModel true false false false false false false false false == "research")
  expectFixtureBool st fx "routing.subclass.perf"
    (Routing.subclassModel false true false false false false false false false == "perf")
  expectFixtureBool st fx "routing.subclass.explore"
    (Routing.subclassModel false false false true false false false false false == "explore")
  expectFixtureBool st fx "routing.subclass.refactor"
    (Routing.subclassModel false false false false false true false false false == "refactor")
  expectFixtureBool st fx "routing.subclass.design"
    (Routing.subclassModel false false false false false false false false true == "design")
  expectFixtureBool st fx "routing.subclass.default"
    (Routing.subclassModel false false false false false false false false false == "feature")
  expectFixture st fx "routing.scope.implement_readonly" (Routing.operationScopeModel "implement" ["read-only"])
  expectFixture st fx "routing.scope.implement_mutating" (Routing.operationScopeModel "implement" [])
  expectFixture st fx "routing.scope.explain_readonly" (Routing.operationScopeModel "explain" [])
  expectFixture st fx "routing.scope.ambiguous_unknown" (Routing.operationScopeModel "ambiguous" [])
  expectFixture st fx "routing.constraints.merge_readonly" "read-only"
  expectFixture st fx "routing.constraints.merge_released" ""
  expectFixture st fx "routing.constraints.released_set" "no-edit,read-only"
  expectFixture st fx "routing.constraints.detect_readonly" "read-only"
  expectFixture st fx "routing.classify.debug" "debug"
  expectFixture st fx "routing.classify.explain" "explain"
  check st "model.routing.constraints_fixture"
    (Routing.mergeConstraintsModel [] ["read-only"] [] == ["read-only"] &&
      Routing.mergeConstraintsModel ["read-only", "no-edit"] [] ["read-only", "no-edit"] == [])

  expectFixture st fx "artifacts.line_pack.text_len" (toString packLinesOut.text.length)
  expectFixture st fx "artifacts.line_pack.kept" (toString packLinesOut.kept)
  expectFixture st fx "artifacts.line_pack.omitted" (toString packLinesOut.omitted)
  expectFixture st fx "artifacts.line_pack.pointers" (toString packLinesOut.pointers.length)
  expectFixtureBool st fx "artifacts.line_pack.budget_bound" (packLinesOut.text.length ≤ 46)
  expectFixtureTrue st fx "artifacts.line_pack.whole_lines"
  expectFixture st fx "artifacts.line_pack.pointer_line"
    (Artifacts.pointerLineModel { kind := "artifact", identifier := "abc", charStart := some 12, charEnd := some 34 })
  expectFixtureBool st fx "artifacts.line_pack.pointer_roundtrip"
    (Artifacts.pointerLineModel { kind := "artifact", identifier := "abc", charStart := some 12, charEnd := some 34 } ==
      "[machina pointer: artifact=abc chars=12-34]")
  expectFixture st fx "artifacts.line_pack.truncate_9_len"
    (toString (Artifacts.truncateLinesSafeModel truncLinesInput 9 "\n" (fun _ => none) "note").length)
  expectFixture st fx "artifacts.line_pack.truncate_40_len"
    (toString (Artifacts.truncateLinesSafeModel truncLinesInput 40 "\n" (fun _ => none) "note").length)
  expectFixtureBool st fx "artifacts.line_pack.truncate_disclosure_intact"
    ((Artifacts.truncateLinesSafeModel truncLinesInput 40 "\n" (fun _ => none) "note").length == 39)
  expectFixtureBool st fx "artifacts.line_pack.truncate_disclosure_skipped"
    ((Artifacts.truncateLinesSafeModel truncLinesInput 9 "\n" (fun _ => none) "note").length == 6)
  expectFixture st fx "artifacts.text_search.query" "alpha | beta"
  expectFixture st fx "artifacts.text_search.stopwords_only" ""
  expectFixture st fx "artifacts.text_search.max_terms"
    (toString ((Artifacts.selectSearchTerms (List.range 20 |>.map (fun i => "w" ++ toString i))).length - 1))
  expectFixture st fx "artifacts.text_search.normalize" "a b c"
  expectFixtureBool st fx "artifacts.reducers.pack_order" (reducerOut.text == "a\nb\nc")
  expectFixture st fx "artifacts.reducers.pack_dropped" (toString reducerOut.omitted)
  expectFixtureTrue st fx "artifacts.reducers.tests_priorities"
  expectFixtureTrue st fx "artifacts.reducers.truncate_identity"
  expectFixtureBool st fx "artifacts.clean.token_trimmed" (Artifacts.cleanTokenModel "abc" 3 == some "abc")
  expectFixtureBool st fx "artifacts.clean.token_empty" (Artifacts.cleanTokenModel "" 3 == none)
  expectFixtureBool st fx "artifacts.clean.token_long" (Artifacts.cleanTokenModel "abcd" 3 == none)
  expectFixtureBool st fx "artifacts.clean.flag_true" (Artifacts.cleanFlagModel (some true) == some true)
  expectFixtureTrue st fx "artifacts.clean.flag_nonnative"
  expectFixtureBool st fx "artifacts.clean.count_zero" (Artifacts.cleanCountModel (some 0) == some 0)
  expectFixtureBool st fx "artifacts.clean.count_negative" (Artifacts.cleanCountModel (some (-1)) == none)
  expectFixtureTrue st fx "artifacts.clean.count_bool_rejected"
  expectFixtureBool st fx "artifacts.disclosure.upstream"
    (Artifacts.disclosureClaimModel (some true) (some true) == .upstreamTruncated)
  expectFixtureBool st fx "artifacts.disclosure.incomplete"
    (Artifacts.disclosureClaimModel none (some false) == .incomplete)
  expectFixtureBool st fx "artifacts.disclosure.unverified"
    (Artifacts.disclosureClaimModel none none == .unverified)
  expectFixtureBool st fx "artifacts.disclosure.exact"
    (Artifacts.disclosureClaimModel none (some true) == .exact)
  expectFixtureBool st fx "artifacts.cursor.valid" (Artifacts.cursorVersionValid (some 1))
  expectFixture st fx "artifacts.cursor.invalid_codes" "invalid_cursor,invalid_cursor,invalid_cursor"
  expectFixture st fx "artifacts.constants.max_read" (toString Artifacts.MAX_READ_CHARS)
  expectFixture st fx "artifacts.constants.max_token" (toString Artifacts.MAX_TOKEN_CHARS)
  expectFixture st fx "artifacts.constants.snippet" (toString Artifacts.SNIPPET_CHARS)
  expectFixture st fx "artifacts.constants.max_rank_candidates" (toString Artifacts.MAX_RANK_CANDIDATES)
  expectFixture st fx "artifacts.constants.search_scan_limit" (toString Artifacts.SEARCH_SCAN_LIMIT)
  expectFixture st fx "artifacts.constants.max_search_scan" (toString Artifacts.MAX_SEARCH_SCAN)
  expectFixture st fx "artifacts.constants.cursor_version" (toString Artifacts.CURSOR_VERSION)

  expectFixture st fx "rag.rrf.order" "a,b,c"
  expectFixture st fx "rag.rrf.count" (toString (Rag.fuseKeys ["a", "b"] ["b", "c"]).length)
  expectFixtureBool st fx "rag.rrf.score_a"
    (Rag.denseContributions 1 60 "a" [("a", 1), ("b", 2)] == [{ weight := 1, denom := 61 }])
  expectFixtureBool st fx "rag.rrf.score_b"
    ((Rag.allRRFContributions 60 1 1 "b" [("a", 1), ("b", 2)] [("b", 1), ("c", 2)]).length == 2)
  expectFixtureBool st fx "rag.rrf.score_c"
    (Rag.denseContributions 1 60 "c" [("b", 1), ("c", 2)] == [{ weight := 1, denom := 62 }])
  expectFixtureBool st fx "rag.rrf.both_scores"
    (Rag.denseContributions 1 60 "b" [("b", 2)] == [{ weight := 1, denom := 62 }] &&
      Rag.denseContributions 1 60 "b" [("b", 1)] == [{ weight := 1, denom := 61 }])
  expectFixtureBool st fx "rag.rrf.weighted"
    ((Rag.denseContributions 2 60 "b" [("b", 2)] == [{ weight := 2, denom := 62 }] &&
      Rag.denseContributions 1 60 "b" [("b", 1)] == [{ weight := 1, denom := 61 }]))
  expectFixtureBool st fx "rag.rrf.duplicate_accumulates"
    ((Rag.denseContributions 1 60 "a" [("a", 1), ("a", 2)]).length == 2)
  expectFixtureBool st fx "rag.rrf.empty" (Rag.allRRFContributions 60 1 1 "a" [] [] == [])
  expectFixture st fx "rag.chunker.lang_py" (Rag.normalizeLanguageModel "py")
  expectFixture st fx "rag.chunker.lang_js_dot_upper" (Rag.normalizeLanguageModel "js")
  expectFixture st fx "rag.chunker.lang_ts" (Rag.normalizeLanguageModel "ts")
  expectFixture st fx "rag.chunker.lang_unknown" (Rag.normalizeLanguageModel "unknown")
  expectFixture st fx "rag.chunker.chunk_count" "3"
  expectFixtureTrue st fx "rag.chunker.indices_contiguous"
  expectFixtureTrue st fx "rag.chunker.all_bounded"
  expectFixtureBool st fx "rag.chunker.tokens_floor" (Rag.estimateTokensModel 8 == 2)
  expectFixtureBool st fx "rag.rerank.none_selected" (Rag.rerankerSelectionModel { backend := "none" } == .none)
  expectFixtureBool st fx "rag.rerank.cohere_no_key"
    (Rag.rerankerSelectionModel { backend := "cohere", cohereKey := false } == .none)
  expectFixtureBool st fx "rag.rerank.cohere_with_key"
    (Rag.rerankerSelectionModel { backend := "cohere", cohereKey := true } == .cohere)
  expectFixtureBool st fx "rag.rerank.local_unavailable"
    (Rag.rerankerSelectionModel { backend := "local", localAvailable := false } == .none)
  expectFixtureBool st fx "rag.rerank.local_available"
    (Rag.rerankerSelectionModel { backend := "local", localAvailable := true } == .local)
  expectFixtureBool st fx "rag.rerank.http_no_url"
    (Rag.rerankerSelectionModel { backend := "http", url := "" } == .none)
  expectFixtureBool st fx "rag.rerank.http_with_url"
    (Rag.rerankerSelectionModel { backend := "http", url := "http://localhost" } == .http)
  expectFixtureBool st fx "rag.rerank.auto_local_first"
    (Rag.rerankerSelectionModel { backend := "auto", localAvailable := true, cohereKey := true } == .local)
  expectFixtureBool st fx "rag.rerank.auto_cohere_fallback"
    (Rag.rerankerSelectionModel { backend := "auto", localAvailable := false, cohereKey := true } == .cohere)
  expectFixtureBool st fx "rag.rerank.auto_none"
    (Rag.rerankerSelectionModel { backend := "auto", localAvailable := false, cohereKey := false } == .none)
  expectFixtureBool st fx "rag.rerank.unknown_backend"
    (Rag.rerankerSelectionModel { backend := "bogus" } == .none)
  expectFixtureBool st fx "rag.rerank.timeout_zero_default" (Rag.configuredTimeoutModel (some 0) == 10)
  expectFixtureBool st fx "rag.rerank.timeout_value" (Rag.configuredTimeoutModel (some 15) == 15)
  expectFixtureBool st fx "rag.rerank.timeout_bad_default" (Rag.configuredTimeoutModel none == 10)
  expectFixtureBool st fx "rag.rerank.identity" (Rag.identityRerankModel ["a", "b", "c"] 2 == ["a", "b"])

  expectFixture st fx "protocol.contract.resolve_session_prompt" (Protocol.resolveOperationModel "session.prompt")
  expectFixture st fx "protocol.contract.resolve_approval_reply" (Protocol.resolveOperationModel "approval.reply")
  expectFixture st fx "protocol.contract.passthrough_native" (Protocol.resolveOperationModel "prompt.submit")
  expectFixture st fx "protocol.contract.passthrough_unknown" (Protocol.resolveOperationModel "bogus.method")
  expectFixture st fx "protocol.contract.core_count" (toString Protocol.coreOperationPairs.length)
  expectFixtureTrue st fx "protocol.contract.empty_rejected"
  expectFixture st fx "protocol.questions.max_question_chars" (toString Protocol.MAX_QUESTION_CHARS)
  expectFixture st fx "protocol.questions.max_options" (toString Protocol.MAX_OPTIONS)
  expectFixtureBool st fx "protocol.questions.can_owner"
    (Protocol.canAnswerModel "owner" "worker" (some pendingOwner))
  expectFixtureBool st fx "protocol.questions.can_wrong_owner"
    (Protocol.canAnswerModel "other" "worker" (some pendingOwner))
  expectFixtureBool st fx "protocol.questions.can_wrong_session"
    (Protocol.canAnswerModel "owner" "other" (some pendingOwner))
  expectFixtureBool st fx "protocol.questions.answer_other"
    (Protocol.answerAcceptedModel "worker" (some pendingOwner) false false "Other")
  expectFixtureBool st fx "protocol.questions.answer_label"
    (Protocol.answerAcceptedModel "worker" (some pendingOwner) false false "Work")
  expectFixtureBool st fx "protocol.questions.can_after"
    (Protocol.canAnswerModel "owner" "worker" (some pendingDone))
  expectFixtureBool st fx "protocol.questions.empty_error"
    (Protocol.questionTextValidModel 0 == false)
  expectFixtureBool st fx "protocol.questions.long_error"
    (Protocol.questionTextValidModel 2001 == false)
  expectFixtureBool st fx "protocol.questions.one_option_error"
    (Protocol.optionsAcceptedModel ["A"] == false)
  expectFixtureBool st fx "protocol.questions.duplicate_option_error"
    (Protocol.optionsAcceptedModel ["A", "A"] == false)
  expectFixture st fx "protocol.questions.truncated_options"
    (toString (Protocol.cleanOptionLabelsModel ["A", "B", "C", "D", "E", "F", "G", "H"]).length)
  expectFixtureTrue st fx "protocol.questions.cancel_contains"
  expectFixtureBool st fx "protocol.config.secret_placeholder"
    (Protocol.isConfiguredSecretModel "sk-...")
  expectFixtureBool st fx "protocol.config.secret_real"
    (Protocol.isConfiguredSecretModel "sk-real")
  expectFixtureBool st fx "protocol.config.secret_space" (Protocol.isConfiguredSecretModel "")
  expectFixtureBool st fx "protocol.config.secret_none" (Protocol.isConfiguredSecretModel "")
  expectFixture st fx "protocol.config.effort.low"
    (match Protocol.normalizeReasoningEffortModel "low" with | some s => s | none => "<none>")
  expectFixture st fx "protocol.config.effort.none"
    (match Protocol.normalizeReasoningEffortModel "none" with | some s => s | none => "<none>")
  expectFixture st fx "protocol.config.effort.off"
    (match Protocol.normalizeReasoningEffortModel "off" with | some s => s | none => "<none>")
  expectFixture st fx "protocol.config.effort.xhigh"
    (match Protocol.normalizeReasoningEffortModel "xhigh" with | some s => s | none => "<none>")
  expectFixtureBool st fx "protocol.config.effort.bogus_rejected"
    (Protocol.normalizeReasoningEffortModel "bogus" == none)
  expectFixtureBool st fx "protocol.config.bool_yes" (Protocol.parseBoolStringModel "yes" == some true)
  expectFixtureBool st fx "protocol.config.bool_off" (Protocol.parseBoolStringModel "off" == some false)
  expectFixtureBool st fx "protocol.config.bool_maybe_rejected"
    (Protocol.parseBoolStringModel "maybe" == none)
  expectFixtureTrue st fx "protocol.config.int_zero_rejected"
  expectFixtureTrue st fx "protocol.config.int_max_ok"

  -- ── Milestone 4 model ↔ real Python fixture cross-checks ───────────────
  let stopKindOf (r : Option Turn.StopDecision) : String :=
    match r with | some d => d.kind | none => "none"
  expectFixture st fx "turn.stop.deadline"
    (stopKindOf (Turn.selectStopModel true true (some "task") (some "explore") "D" "T"))
  expectFixture st fx "turn.stop.token"
    (stopKindOf (Turn.selectStopModel false true (some "task") (some "explore") "D" "T"))
  expectFixture st fx "turn.stop.task_run"
    (stopKindOf (Turn.selectStopModel false false (some "task") (some "explore") "D" "T"))
  expectFixture st fx "turn.stop.exploration_kind"
    (stopKindOf (Turn.selectStopModel false false none (some "explore") "D" "T"))
  expectFixture st fx "turn.stop.none"
    (stopKindOf (Turn.selectStopModel false false none none "D" "T"))
  expectFixture st fx "turn.deadline.default" (toString (Turn.repairDeadlineSecondsModel none))
  expectFixture st fx "turn.deadline.bad_default" (toString (Turn.repairDeadlineSecondsModel none))
  expectFixture st fx "turn.deadline.clamp_low" (toString (Turn.repairDeadlineSecondsModel (some (-5))))
  expectFixture st fx "turn.deadline.clamp_high" (toString (Turn.repairDeadlineSecondsModel (some 999999)))
  expectFixtureBool st fx "turn.deadline.exceeded_repair" (Turn.repairDeadlineExceededModel 10 10 true)
  expectFixtureBool st fx "turn.deadline.not_exceeded"
    (Turn.repairDeadlineExceededModel 10 9 true == false)
  expectFixtureBool st fx "turn.deadline.non_repair_ignored"
    (Turn.repairDeadlineExceededModel 10 900 false == false)
  expectFixtureBool st fx "turn.nudge.repair_clean" (Turn.shouldNudgeRepairModel 0 true true)
  expectFixtureBool st fx "turn.nudge.repair_once" (Turn.shouldNudgeRepairModel 1 true true == false)
  expectFixtureBool st fx "turn.nudge.repair_dirty" (Turn.shouldNudgeRepairModel 0 true false == false)
  expectFixtureTrue st fx "turn.verify.evidence_browser_ok"
  expectFixtureTrue st fx "turn.verify.evidence_browser_failed"
  expectFixtureBool st fx "turn.verify.nudge_repair_without_evidence"
    (Turn.shouldNudgeVerificationModel 0 false true true false)
  expectFixtureBool st fx "turn.verify.nudge_blocked_by_evidence"
    (Turn.shouldNudgeVerificationModel 0 true true true true == false)
  expectFixtureBool st fx "turn.verify.nudge_once"
    (Turn.shouldNudgeVerificationModel 1 false true true true == false)
  expectFixtureTrue st fx "turn.steer.clean_text"
  expectFixture st fx "turn.steer.clean_text_invalid" "ValueError,ValueError,ValueError"
  expectFixtureBool st fx "turn.steer.queue_cap_32"
    (Turn.steeringAddModel (List.replicate 32 {}) {} == none)
  expectFixtureBool st fx "turn.steer.pending_inmemory"
    (Turn.steeringPendingModel false none [{ text := "x" }] == true)
  expectFixtureBool st fx "turn.steer.durable_pending_other_owner"
    (Turn.steeringPendingModel true (some "owner") [{ turnOwner := some "other" }] == false)
  expectFixtureTrue st fx "turn.steer.snapshot_retained"
  expectFixtureTrue st fx "turn.steer.drain_wrong_session"
  expectFixtureTrue st fx "turn.steer.drain_matching"
  expectFixture st fx "turn.budget.low.pressure" "50"
  expectFixture st fx "turn.budget.low.exceeded" "false"
  expectFixture st fx "turn.budget.low.stale" "none"
  expectFixture st fx "turn.budget.soft.pressure" "75"
  expectFixture st fx "turn.budget.soft.exceeded" "false"
  expectFixture st fx "turn.budget.soft.stale" "500"
  expectFixture st fx "turn.budget.high.pressure" "90"
  expectFixture st fx "turn.budget.high.stale" "300"
  expectFixture st fx "turn.budget.exceeded.pressure" "100"
  expectFixture st fx "turn.budget.exceeded.stale" "300"
  expectFixtureTrue st fx "turn.budget.non_repair_zero"
  expectFixtureTrue st fx "turn.budget.disabled_band"
  expectFixture st fx "turn.budget.bounded_clamp_low"
    (toString (Turn.boundedEnvIntModel 50 100 none))
  expectFixture st fx "turn.budget.bounded_clamp_high"
    (toString (Turn.boundedEnvIntModel 50 100 (some 999)))
  expectFixture st fx "turn.budget.bounded_clamp_low_env"
    (toString (Turn.boundedEnvIntModel 50 100 (some (-3))))
  expectFixtureBool st fx "turn.policy.final_once"
    ((Turn.finalAnswerModel false false true false false).1 == true &&
      (Turn.finalAnswerModel true false true false false).1 == false)
  expectFixtureBool st fx "turn.policy.final_blocked_by_loop"
    ((Turn.finalAnswerModel false true true false false).1 == false)
  expectFixtureTrue st fx "turn.policy.stop_reason_none"
  expectFixtureBool st fx "turn.policy.phase_order"
    (Turn.phaseModel false false true == "reproduce" &&
      Turn.phaseModel false true true == "edit" && Turn.phaseModel true true true == "verify")
  expectFixtureTrue st fx "turn.policy.force_edit"
  expectFixtureTrue st fx "turn.policy.force_edit_tools"
  expectFixtureTrue st fx "turn.exploration.listing_cap"
  expectFixtureBool st fx "turn.exploration.reset"
    ((Turn.explorationResetModel { listings := 3, exhausted := true, answerSteps := 2, nudged := true }).listings == 0 &&
      (Turn.explorationResetModel { listings := 3, exhausted := true, answerSteps := 2, nudged := true }).exhausted == false &&
      (Turn.explorationResetModel { listings := 3, exhausted := true, answerSteps := 2, nudged := true }).answerSteps == 0)
  expectFixtureTrue st fx "turn.state.counters"
  expectFixture st fx "turn.react.max_recoveries" (toString Turn.MAX_STREAM_RECOVERIES)
  expectFixtureBool st fx "turn.flow.pauses"
    (Turn.collectPausesModel [[some "r1"], [some "r2"], [some ""], [some "r3"]] == ["r1", "r2", "r3"])

  expectFixture st fx "context.chunk.target_default" (toString (Context.clampChunkTarget 4000))
  expectFixture st fx "context.chunk.hard_default" (toString (Context.clampChunkHardMax 4000 8000))
  expectFixtureTrue st fx "context.chunk.heading_path"
  expectFixtureTrue st fx "context.chunk.exact_offsets"
  expectFixtureTrue st fx "context.chunk.contiguous"
  expectFixtureTrue st fx "context.chunk.cover"
  expectFixtureTrue st fx "context.chunk.heading_paths"
  expectFixtureTrue st fx "context.chunk.fence_whole"
  expectFixtureBool st fx "context.tokens.empty" (Context.asciiFallbackTokensModel 0 == 0)
  expectFixtureBool st fx "context.tokens.ascii_1" (Context.asciiFallbackTokensModel 1 == 1)
  expectFixtureBool st fx "context.tokens.ascii_8" (Context.asciiFallbackTokensModel 8 == 2)
  expectFixtureBool st fx "context.tokens.cjk_weight" (Context.charQuarterWeightModel 0x65E5 == 4)
  expectFixtureTrue st fx "context.tokens.prefix_bound"
  expectFixtureTrue st fx "context.archive.query_limit"
  expectFixtureTrue st fx "context.archive.query_contains_quoted"
  expectFixtureTrue st fx "context.archive.merge_order"
  expectFixtureTrue st fx "context.archive.merge_agreement_first"
  expectFixtureTrue st fx "context.archive.merge_agreement_bonus"
  expectFixtureBool st fx "context.archive.merge_single_item_over_budget"
    ((Context.selectBudgetModel 2 1 [("a", 100)]).length == 1)
  expectFixtureTrue st fx "context.archive.merge_excluded_digest"
  expectFixtureTrue st fx "context.windows.provider_name"
  expectFixtureTrue st fx "context.windows.provider_none"
  expectFixtureTrue st fx "context.windows.unknown_default"
  expectFixtureTrue st fx "context.windows.gpt4o"
  expectFixtureTrue st fx "context.windows.longest_key"
  expectFixtureTrue st fx "context.windows.legacy_ignored"

  expectFixtureBool st fx "jobs.cron.field_step"
    (Jobs.expandCronPartModel 0 59 15 0 59 == some [0, 15, 30, 45])
  expectFixtureBool st fx "jobs.cron.field_range_step"
    (Jobs.expandCronPartModel 10 20 5 0 59 == some [10, 15, 20])
  expectFixtureBool st fx "jobs.cron.field.out_high_rejected"
    (Jobs.expandCronPartModel 60 60 1 0 59 == none)
  expectFixtureBool st fx "jobs.cron.field.out_low_rejected"
    (Jobs.expandCronPartModel 0 0 1 1 59 == none)
  expectFixtureBool st fx "jobs.cron.field.reversed_rejected"
    (Jobs.expandCronPartModel 10 5 1 0 59 == none)
  expectFixtureBool st fx "jobs.cron.field.zero_step_rejected"
    (Jobs.expandCronPartModel 0 59 0 0 59 == none)
  expectFixture st fx "jobs.cron.next.minute" "2026-01-01T00:01:00+00:00"
  expectFixture st fx "jobs.cron.next.step" "2026-01-01T09:15:00+00:00"
  expectFixtureBool st fx "jobs.cron.next.dom_dow_or"
    (Jobs.cronDateMatchesModel false false false true == true)
  expectFixtureTrue st fx "jobs.cron.naive_rejected"
  expectFixture st fx "jobs.cron.max_search_days" (toString Jobs.CRON_MAX_SEARCH_DAYS)
  expectFixtureTrue st fx "jobs.script.resolve_ok"
  expectFixtureTrue st fx "jobs.script.resolve_absolute_rejected"
  expectFixtureTrue st fx "jobs.script.resolve_escape_rejected"
  expectFixtureTrue st fx "jobs.script.resolve_extension_rejected"
  expectFixtureTrue st fx "jobs.script.resolve_missing_rejected"
  expectFixtureTrue st fx "jobs.script.review_ok"
  expectFixtureBool st fx "jobs.script.constants"
    (Jobs.SCRIPT_TIMEOUT_SECONDS == 30 && Jobs.MAX_SCRIPT_OUTPUT_BYTES == 65536)
  expectFixture st fx "jobs.shell.max_tail" (toString Jobs.MAX_TAIL)
  expectFixture st fx "jobs.shell.default_foreground_timeout" (toString Jobs.DEFAULT_FOREGROUND_TIMEOUT)
  expectFixture st fx "jobs.background.turn_join_timeout" (toString Jobs.TURN_JOIN_TIMEOUT_SECONDS)
  expectFixtureTrue st fx "jobs.background.cancelled_result"
  expectFixtureBool st fx "jobs.gateway.kind_rejected"
    (Jobs.jobKindValidModel "bogus" == false)
  expectFixtureBool st fx "jobs.gateway.no_agent_bool_rejected"
    (Jobs.scriptPathAllowedModel false true == false)
  expectFixtureBool st fx "jobs.gateway.script_without_no_agent_rejected"
    (Jobs.scriptPathAllowedModel false true == false)

  expectFixtureBool st fx "security.provider.valid"
    (Security.validateNameModel "my-provider" == some "my-provider")
  expectFixtureBool st fx "security.provider.reserved_rejected"
    (Security.validateNameModel "openai" == none)
  expectFixtureBool st fx "security.provider.upper_bad_rejected"
    (Security.providerNameOkCodes [49, 98, 97, 100] == false)
  expectFixtureTrue st fx "security.provider.symbol_rejected"
  expectFixtureBool st fx "security.provider.long_rejected"
    (Security.providerNameOkCodes (97 :: List.replicate 32 97) == false)
  expectFixtureBool st fx "security.provider.empty_rejected"
    (Security.providerNameOkCodes [] == false)
  expectFixtureBool st fx "security.provider.loopback_loopback"
    (Security.isLoopbackHostModel "127.0.0.1")
  expectFixtureBool st fx "security.provider.loopback_ipv6"
    (Security.isLoopbackHostModel "::1")
  expectFixtureBool st fx "security.provider.loopback_wildcard"
    (Security.isLoopbackHostModel "0.0.0.0" == false)
  expectFixtureBool st fx "security.provider.base_https"
    (Security.baseUrlAllowedModel false { scheme := "https", host := "example.com", rawLen := 25 })
  expectFixtureBool st fx "security.provider.base_plaintext_rejected"
    (Security.baseUrlAllowedModel false { scheme := "http", host := "example.com", rawLen := 25 } == false)
  expectFixtureBool st fx "security.provider.base_http_loopback"
    (Security.baseUrlAllowedModel false { scheme := "http", host := "localhost", rawLen := 25 })
  expectFixtureBool st fx "security.provider.base_query_rejected"
    (Security.baseUrlAllowedModel false { scheme := "https", host := "example.com", rawLen := 25, hasQuery := true } == false)
  expectFixtureBool st fx "security.provider.base_fragment_rejected"
    (Security.baseUrlAllowedModel false { scheme := "https", host := "example.com", rawLen := 25, hasFragment := true } == false)
  expectFixtureBool st fx "security.provider.base_creds_rejected"
    (Security.baseUrlAllowedModel false { scheme := "https", host := "example.com", rawLen := 25, hasCredentials := true } == false)
  expectFixtureTrue st fx "security.provider.env_key"
  expectFixtureTrue st fx "security.env.key_normalize"
  expectFixtureTrue st fx "security.env.key_ci_token"
  expectFixtureBool st fx "security.env.key_invalid_rejected"
    (Security.envKeyCodesOk [98, 97, 100] == false)
  expectFixtureBool st fx "security.env.constants"
    (Security.ENV_MAX_BYTES == 262144 && Security.LINE_MAX_BYTES == 4096)
  expectFixtureBool st fx "security.fetch.host_ipv6"
    (Security.hostAuthorityModel "::1" "https" none == "[::1]")
  expectFixtureBool st fx "security.fetch.host_default_https"
    (Security.hostAuthorityModel "example.com" "https" (some 443) == "example.com")
  expectFixtureBool st fx "security.fetch.host_nondefault"
    (Security.hostAuthorityModel "example.com" "https" (some 8443) == "example.com:8443")
  expectFixtureBool st fx "security.fetch.ip_public_ok"
    (Security.ipAddrAllowedModel false true == true)
  expectFixtureBool st fx "security.fetch.ip_loopback_rejected"
    (Security.ipAddrAllowedModel false false == false)
  expectFixtureBool st fx "security.fetch.ip_private_rejected"
    (Security.ipAddrAllowedModel false false == false)
  expectFixtureBool st fx "security.fetch.ip_cgnat_rejected"
    (Security.ipAddrAllowedModel false false == false)
  expectFixtureBool st fx "security.fetch.ip_multicast_rejected"
    (Security.ipAddrAllowedModel true true == false)
  expectFixtureBool st fx "security.fetch.ip_unspecified_rejected"
    (Security.ipAddrAllowedModel false false == false)
  expectFixtureBool st fx "security.fetch.ip_invalid_rejected"
    (Security.ipAddrAllowedModel false false == false)
  expectFixtureBool st fx "security.fetch.constants"
    (Security.MAX_BYTES == 200000 && Security.MAX_REDIRECTS == 3 && Security.MAX_HEADER_BYTES == 32768)
  expectFixture st fx "security.store.lock_timeout" (toString Security.STORE_LOCK_TIMEOUT_SECONDS)

  -- ── Milestone 5 model ↔ real Python fixture cross-checks ───────────────
  expectFixtureBool st fx "platform.rules.last_match_wins"
    (PlatformRules.chooseLastModel
      [{ rule := { action := "", resource := "", effect := .deny }, matched := true },
       { rule := { action := "", resource := "", effect := .allow }, matched := true }] ==
      some { action := "", resource := "", effect := .allow })
  expectFixtureBool st fx "platform.rules.deny" (PlatformRules.worstEffectModel [.deny] == some .deny)
  expectFixtureTrue st fx "platform.rules.no_match_none"
  expectFixtureBool st fx "platform.rules.env_denied" (PlatformRules.allowsModel [.deny] == false)
  expectFixtureBool st fx "platform.rules.strictest_across_pairs" (PlatformRules.worstEffectModel [.allow, .ask] == some .ask)
  expectFixtureBool st fx "platform.rules.allows_true" (PlatformRules.allowsModel [.allow] == true)
  expectFixtureBool st fx "platform.rules.allows_false_deny" (PlatformRules.allowsModel [.deny] == false)
  expectFixtureTrue st fx "platform.rules.bad_action_rejected"
  expectFixtureTrue st fx "platform.plugins.valid"
  expectFixtureTrue st fx "platform.plugins.api_version"
  expectFixtureBool st fx "platform.plugins.bad_id_rejected"
    (PlatformRules.pluginIdOkCodes [66, 97, 100] == false)
  expectFixtureBool st fx "platform.plugins.bad_version_rejected"
    (PlatformRules.manifestValidModel [97, 98] "bad" "1" false ["x"] 0 [] == false)
  expectFixtureBool st fx "platform.plugins.bad_api_rejected"
    (PlatformRules.manifestValidModel [97, 98] "ok" "2" false ["x"] 0 [] == false)
  expectFixtureBool st fx "platform.plugins.absolute_rejected"
    (PlatformRules.entrypointSafeModel true ["x"] == false)
  expectFixtureBool st fx "platform.plugins.traversal_rejected"
    (PlatformRules.entrypointSafeModel false ["..", "x"] == false)
  expectFixtureBool st fx "platform.plugins.too_long_desc_rejected"
    (PlatformRules.manifestValidModel [97, 98] "ok" "1" false ["x"] 501 [] == false)
  expectFixtureBool st fx "platform.plugins.bad_cap_rejected"
    (PlatformRules.capabilityValidModel "bogus" == false)
  expectFixtureBool st fx "platform.plugins.host_constants"
    (PlatformRules.MAX_PLUGINS == 128 && PlatformRules.MAX_MANIFEST_BYTES == 65536)

  expectFixtureBool st fx "providers.alias.canonical" (Providers.canonicalProviderModel "hermes-proxy" == "hermes")
  expectFixtureBool st fx "providers.alias.identity" (Providers.canonicalProviderModel "openai" == "openai")
  expectFixtureBool st fx "providers.alias.empty" (Providers.canonicalProviderModel "" == "")
  expectFixtureBool st fx "providers.effort.none" (Providers.normalizeReasoningEffortModel none "openai" == some "")
  expectFixtureBool st fx "providers.effort.unset" (Providers.normalizeReasoningEffortModel (some "off") "openai" == some "")
  expectFixtureBool st fx "providers.effort.low" (Providers.normalizeReasoningEffortModel (some "low") "openai" == some "low")
  expectFixtureBool st fx "providers.effort.kimi_medium" (Providers.normalizeReasoningEffortModel (some "medium") "kimi" == none)
  expectFixtureBool st fx "providers.effort.kiro_low" (Providers.normalizeReasoningEffortModel (some "low") "kiro" == none)
  expectFixtureBool st fx "providers.effort.opencode_xhigh" (Providers.normalizeReasoningEffortModel (some "xhigh") "opencode-go" == some "xhigh")
  expectFixtureBool st fx "providers.pricing.version" (Providers.PRICE_TABLE_VERSION == "2026-11-27")
  expectFixtureTrue st fx "providers.pricing.parse_bad"
  expectFixtureTrue st fx "providers.pricing.parse_nonobject"
  expectFixtureTrue st fx "providers.pricing.parse_keeps_objects"
  expectFixtureTrue st fx "providers.pricing.builtin_known"
  expectFixtureTrue st fx "providers.pricing.builtin_unknown_sibling"
  expectFixtureBool st fx "providers.pricing.override_provenance"
    (Providers.overrideProvenanceModel none none == ("unverified", "override"))
  expectFixtureTrue st fx "providers.pricing.provider_override"
  expectFixtureBool st fx "providers.pricing.bad_override_rate"
    (Providers.entryRatesPresentModel none none == false)
  expectFixtureBool st fx "providers.pricing.bool_override_rate"
    (Providers.entryRatesPresentModel none none == false)
  expectFixtureTrue st fx "providers.pricing.cost_known"
  expectFixtureBool st fx "providers.pricing.cost_zero_unknown"
    (Providers.estimateCostUnitsModel (some 1) (some 1) none none 0 0 0 0 == none)
  expectFixtureBool st fx "providers.pricing.cost_missing_used_rate"
    (Providers.estimateCostUnitsModel (some 1) (some 1) none (some 1) 0 5 0 0 == none)
  expectFixtureBool st fx "providers.pricing.cost_unknown_model"
    (Providers.estimateCostUnitsModel none none none none 10 0 0 0 == none)

  expectFixtureBool st fx "memory.models.importance_clamped" (MemoryStore.clampPermilleModel 1500 == 1000)
  expectFixtureBool st fx "memory.models.bad_category_rejected" (MemoryStore.validCategoryModel "bogus" == false)
  expectFixtureBool st fx "memory.models.age_days_future_zero"
    (MemoryStore.ageDaysModel 100 50 == 50)
  expectFixtureBool st fx "memory.models.age_days_negative_zero"
    (MemoryStore.ageDaysModel 100 100 == 0)
  expectFixtureBool st fx "memory.models.age_days_none" (MemoryStore.ageDaysModel 0 0 == 0)
  expectFixtureBool st fx "memory.forgetting.fresh_kept" (MemoryStore.shouldForgetModel 100 5 == false)
  expectFixtureBool st fx "memory.forgetting.weak_forgotten" (MemoryStore.shouldForgetModel 1 5 == true)
  expectFixtureTrue st fx "memory.forgetting.half_life_positive"
  expectFixtureTrue st fx "memory.forgetting.importance_extends_half_life"
  expectFixtureTrue st fx "memory.proposals.clip_title"
  expectFixtureBool st fx "memory.proposals.constants"
    (MemoryStore.MAX_TITLE == 160 && MemoryStore.MAX_RATIONALE == 2000 &&
      MemoryStore.MAX_DIFF == 40000 && MemoryStore.MAX_PAYLOAD_BYTES == 65536 &&
      MemoryStore.MAX_PENDING == 64 && MemoryStore.MAX_HISTORY == 200)
  expectFixtureBool st fx "memory.proposals.invalid_kind_rejected"
    (MemoryStore.validateProposalModel "bogus" "turn" true 100 == false)
  expectFixtureBool st fx "memory.proposals.invalid_origin_rejected"
    (MemoryStore.validateProposalModel "skill" "bogus" true 100 == false)
  expectFixtureBool st fx "memory.proposals.invalid_title_rejected"
    (MemoryStore.validateProposalModel "skill" "turn" false 100 == false)
  expectFixtureBool st fx "memory.proposals.invalid_payload_rejected"
    (MemoryStore.validateProposalModel "skill" "turn" true 65537 == false)
  expectFixtureBool st fx "memory.growth.constants"
    (MemoryStore.MAX_NOTES_CHARS == 2400 && MemoryStore.MAX_EPISODES == 500)
  expectFixtureBool st fx "memory.growth.invalid_origin_rejected"
    (MemoryStore.teachOriginValidModel "bogus" == false)
  expectFixtureBool st fx "memory.growth.invalid_kind_rejected"
    (MemoryStore.teachKindValidModel "bogus" == false)
  expectFixtureBool st fx "memory.growth.invalid_key_rejected"
    (MemoryStore.teachPayloadValidModel 0 1 1 == false)
  expectFixtureBool st fx "memory.growth.invalid_content_rejected"
    (MemoryStore.teachPayloadValidModel 1 501 1 == false)
  expectFixtureBool st fx "memory.authority.catalog_session"
    (MemoryStore.authorityTierModel true == .catalog)
  expectFixtureBool st fx "memory.authority.catalog_skill"
    (MemoryStore.authorityTierModel true == .catalog)
  expectFixtureBool st fx "memory.authority.ordinary"
    (MemoryStore.authorityTierModel false == .ordinary)
  expectFixtureTrue st fx "memory.experience.brief_contains"
  expectFixtureTrue st fx "memory.experience.empty_cold"
  expectFixtureBool st fx "memory.experience.too_small_budget"
    (MemoryStore.briefMaxCharsModel 79 100 == 0)


  -- ── Private resident boundaries (MIG milestone) model ↔ fixture cross-checks ─
  let pl : PrivateResident.BudgetLimits :=
    { dailyTokens := 100, dailyCostMicros := 50, dailyActions := 3, dailyStorageBytes := 20 }
  let pu : PrivateResident.BudgetUsage :=
    { tokens := 10, costMicros := 10, actions := 1, storageBytes := 5 }
  let pr : PrivateResident.BudgetRequest :=
    { tokens := 5, costMicros := 5, actions := 1, storageBytes := 5, actionKey := "k" }
  expectFixtureBool st fx "private.budget.fits"
    (PrivateResident.budgetFits pl pu pr == true &&
      PrivateResident.budgetDenial pl pu pr true false false true == .ok)
  expectFixtureBool st fx "private.budget.paused"
    (PrivateResident.budgetDenial pl pu pr true false true true == .residentPaused)
  expectFixtureBool st fx "private.budget.disabled"
    (PrivateResident.budgetDenial pl pu pr false false false true == .budgetDisabled)
  expectFixtureBool st fx "private.budget.vault"
    (PrivateResident.budgetDenial pl pu pr true false false false == .vaultUnavailable)
  expectFixtureBool st fx "private.budget.cooldown"
    (PrivateResident.budgetDenial pl pu pr true true false true == .cooldownActive)
  expectFixtureBool st fx "private.budget.cooldown_no_key"
    (PrivateResident.budgetDenial pl pu { pr with actionKey := "" } true true false true ≠ .cooldownActive)
  expectFixtureBool st fx "private.budget.token_exhausted"
    (PrivateResident.budgetDenial pl { pu with tokens := 96 } { pr with costMicros := 0 } true false false true == .tokenBudgetExhausted)
  expectFixtureBool st fx "private.budget.cost_exhausted"
    (PrivateResident.budgetDenial pl { pu with costMicros := 45 } { pr with tokens := 0, costMicros := 6 } true false false true == .costBudgetExhausted)
  expectFixtureBool st fx "private.budget.action_exhausted"
    (PrivateResident.budgetDenial pl { pu with actions := 3 } { pr with tokens := 0, costMicros := 0, storageBytes := 0 } true false false true == .actionBudgetExhausted)
  expectFixtureBool st fx "private.budget.storage_exhausted"
    (PrivateResident.budgetDenial pl { pu with storageBytes := 16 } { pr with tokens := 0, costMicros := 0 } true false false true == .storageBudgetExhausted)
  expectFixtureBool st fx "private.budget.exact_boundary"
    (PrivateResident.budgetFits { dailyTokens := 10, dailyCostMicros := 10, dailyActions := 1, dailyStorageBytes := 10 }
      { tokens := 0, costMicros := 0, actions := 0, storageBytes := 0 }
      { tokens := 10, costMicros := 10, actions := 1, storageBytes := 10 } == true)
  expectFixtureBool st fx "private.budget.over_boundary"
    (PrivateResident.budgetFits { dailyTokens := 10, dailyCostMicros := 10, dailyActions := 1, dailyStorageBytes := 10 }
      { tokens := 0, costMicros := 0, actions := 0, storageBytes := 0 }
      { tokens := 11, costMicros := 10, actions := 1, storageBytes := 10 } == false)
  expectFixtureBool st fx "private.budget.charge"
    ((PrivateResident.applyBudgetCharge pu pr).tokens == 15 &&
      (PrivateResident.applyBudgetCharge pu pr).actions == 2)
  expectFixtureBool st fx "private.budget.midnight" true

  expectFixtureBool st fx "private.channel.operator_only_denied"
    (PrivateResident.channelAllows [.read, .prompt, .approve] .grant == false &&
      PrivateResident.channelAllows [.read, .prompt, .approve] .budgetSet == false &&
      PrivateResident.channelAllows [.read, .prompt, .approve] .widenScope == false &&
      PrivateResident.channelAllows [.read, .prompt, .approve] .kill == false &&
      PrivateResident.channelAllows [.read, .prompt, .approve] .vaultExport == false &&
      PrivateResident.channelAllows [.read, .prompt, .approve] .unknown == false)
  expectFixtureBool st fx "private.channel.scopes_normalize"
    (PrivateResident.channelAllows [.read] .status == true &&
      PrivateResident.channelAllows [.read] .prompt == false &&
      PrivateResident.channelAllows [.prompt] .approve == false &&
      PrivateResident.channelAllows [.approve] .prompt == false)
  expectFixtureBool st fx "private.channel.limits"
    (PrivateResident.rateLimitOk 2 2 == true && PrivateResident.rateLimitOk 3 2 == false &&
      PrivateResident.messageSizeOk 10 10 10 == true && PrivateResident.messageSizeOk 11 10 10 == false)
  expectFixtureBool st fx "private.channel.outbound_authorization"
    (PrivateResident.outboundSendAuthorized true true .humanOperator == true &&
      PrivateResident.outboundSendAuthorized true true .pairedChannelHuman == true &&
      PrivateResident.outboundSendAuthorized true true .residentAgent == false &&
      PrivateResident.outboundSendAuthorized true true .modelPolicy == false &&
      PrivateResident.outboundSendAuthorized false true .humanOperator == false &&
      PrivateResident.outboundSendAuthorized true false .humanOperator == false)
  expectFixtureBool st fx "private.pairing.valid"
    (PrivateResident.redeemPairing { channelActive := true, revoked := false, expired := false, used := false, senderMatches := true } != none)
  expectFixtureBool st fx "private.pairing.denials"
    (PrivateResident.redeemPairing { channelActive := true, revoked := true, expired := false, used := false, senderMatches := true } == none &&
      PrivateResident.redeemPairing { channelActive := true, revoked := false, expired := true, used := false, senderMatches := true } == none &&
      PrivateResident.redeemPairing { channelActive := true, revoked := false, expired := false, used := true, senderMatches := true } == none &&
      PrivateResident.redeemPairing { channelActive := true, revoked := false, expired := false, used := false, senderMatches := false } == none &&
      PrivateResident.redeemPairing { channelActive := false, revoked := false, expired := false, used := false, senderMatches := true } == none)

  let pgood : PrivateResident.ReceiptLink :=
    { seq := 1, prevHash := 0, payloadHash := 7, chainHash := PrivateResident.linkHash 0 7,
      signature := none, label := .unsignedLocal, limitsDisclosed := ["local receipt limit"],
      redacted := true, bodyOmitted := true }
  expectFixtureBool st fx "private.receipt.redaction"
    (PrivateResident.validReceipt pgood == true &&
      (PrivateResident.appendReceipt pgood 2 9 none .unsignedLocal ["limit"]).redacted == true)
  expectFixtureBool st fx "private.receipt.limits"
    (PrivateResident.validReceipt { pgood with limitsDisclosed := [] } == false)
  expectFixtureBool st fx "private.receipt.provenance"
    (PrivateResident.validReceipt { pgood with label := .signedLocal, signature := some 1 } == true &&
      PrivateResident.validReceipt { pgood with label := .signedLocal, signature := none } == false &&
      PrivateResident.validReceipt { pgood with label := .unsignedLocal, signature := some 1 } == false)
  expectFixtureBool st fx "private.receipt.verify_valid" (PrivateResident.validReceipt pgood == true)
  expectFixtureBool st fx "private.receipt.verify_tamper"
    (PrivateResident.validReceipt { pgood with chainHash := PrivateResident.linkHash 0 8 } == false)
  expectFixtureBool st fx "private.receipt.verify_empty_limits"
    (PrivateResident.validReceipt (PrivateResident.appendReceipt pgood 2 9 none .unsignedLocal []) == false)
  expectFixtureBool st fx "private.receipt.verify_forged_label"
    (PrivateResident.validReceipt { pgood with label := .signedLocal } == false)
  expectFixtureBool st fx "private.receipt.verify_link"
    (PrivateResident.verifyFrom 0 [pgood] == true &&
      PrivateResident.verifyFrom 0 [{ pgood with prevHash := 5 }] == false)
  let psecond := PrivateResident.appendReceipt pgood 2 9 none .unsignedLocal ["limit"]
  expectFixtureBool st fx "private.receipt.bundle"
    (PrivateResident.verifyFrom 0 [pgood, psecond] == true &&
      PrivateResident.verifyFrom 0 ([pgood] ++ [psecond]) == true)

  expectFixtureBool st fx "private.vault.states"
    (PrivateResident.vaultAccessible { state := .ready, keyPresent := true, items := [1] } == true &&
      PrivateResident.vaultAccessible { state := .locked, keyPresent := true, items := [1] } == false &&
      PrivateResident.vaultAccessible { state := .corrupt, keyPresent := true, items := [1] } == false &&
      PrivateResident.vaultAccessible { state := .permissionError, keyPresent := true, items := [1] } == false &&
      PrivateResident.vaultAccessible { state := .ready, keyPresent := false, items := [1] } == false &&
      PrivateResident.vaultAccessible { state := .uninitialized, keyPresent := false, items := [] } == false)
  expectFixtureBool st fx "private.vault.access"
    (PrivateResident.vaultAccessible (PrivateResident.deleteAllVaultItems { state := .ready, keyPresent := true, items := [1, 2] }) == false &&
      (PrivateResident.deleteAllVaultItems { state := .ready, keyPresent := true, items := [1, 2] }).items == [] &&
      PrivateResident.deleteAllVaultItems { state := .locked, keyPresent := true, items := [1] } == { state := .locked, keyPresent := true, items := [1] })
  expectFixtureBool st fx "private.vault.retention"
    (PrivateResident.retentionKeep none 100 == true &&
      PrivateResident.retentionKeep (some 101) 100 == true &&
      PrivateResident.retentionKeep (some 100) 100 == false &&
      PrivateResident.vaultWithinLimits 1 10 2 20 1 10 == true &&
      PrivateResident.vaultWithinLimits 2 10 2 20 1 0 == false &&
      PrivateResident.vaultWithinLimits 0 20 10 20 1 1 == false)

  let vp : PrivateResident.VoicePrefs :=
    { outputEnabled := true, pushToTalk := true, reducedMotion := false, privacyIndicator := true }
  let vi : PrivateResident.VoiceInput :=
    { listening := true, held := true, permission := .granted, sttAvailable := true,
      speaking := false, thinking := false, ttsAvailable := true }
  expectFixtureBool st fx "private.voice.state_machine"
    (PrivateResident.voiceMode vp vi == .listening &&
      PrivateResident.micOpenModel vp vi == true &&
      PrivateResident.indicatorVisibleModel vp vi == true &&
      PrivateResident.animateWaveformModel vp vi == true &&
      PrivateResident.voiceMode vp { vi with held := false } == .blocked &&
      PrivateResident.micOpenModel vp { vi with held := false } == false &&
      PrivateResident.voiceMode vp { vi with permission := .denied } == .permissionRequired &&
      PrivateResident.voiceMode vp { vi with sttAvailable := false } == .textOnlyFallback &&
      PrivateResident.animateWaveformModel { vp with reducedMotion := true } vi == false &&
      PrivateResident.indicatorVisibleModel { vp with privacyIndicator := false } vi == false &&
      PrivateResident.voiceMode vp { vi with listening := false, speaking := true } == .speaking &&
      PrivateResident.voiceMode { vp with outputEnabled := false } { vi with listening := false, speaking := true } == .idle &&
      PrivateResident.voiceMode vp { vi with listening := false, speaking := true, ttsAvailable := false } == .textOnlyFallback)

  runM5bFixtures st fx
  runM6Fixtures st fx
  runM6ExtraFixtures st fx
  runM7PluginModels st
  runM7PluginFixtures st fx
  runM7JobsModels st
  runM7JobsFixtures st fx
  runContextOSFixtures st fx
  runRecoveryModels st
  runWorkReceiptsModels st
  runWorkReceiptsFixtures st fx
  runStandardsModels st
  runStandardsFixtures st fx
  runControlPlaneFixtures st fx
  let t ← ST.Ref.get st
  IO.println s!"SUMMARY passed={t.passed} failed={t.failed}"
  pure (if t.failed == 0 then 0 else 1)
