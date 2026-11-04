#!/usr/bin/env python3
# DR-5 startup timeout: removing the service method and two messages exactly
# reproduces prior projection 9f338f2287cf7127b760b5dfaf4e86a5f5152fb38234fb9c5ca94949db3e271d.
# DR-5 observation fields: removing the message, three enums and two optional
# slots exactly reproduces prior projection f45ebbb8cfa1ed81f29cf18c4e6df03314ee45d4584229d2a8daa1b9e16bdc73.
# DR-5 local configuration: removing method, three messages, op enum and action 29
# exactly reproduces prior projection ab44d75d4ef6bca60864c7150c44f381c318aaa642db143aad619951fa4ff44a.
# DR-5 capability query: removing only its service method and two messages
# exactly reproduces previous projection 09f98f645608b84b2eb9dbaede79f2b0d3750e8e6c337f2b254eca2b0da990ce.
# DR-5 (2026-09-07): measured additive RemoteSshIdentity, TransportOptions,
# and optional RequestMeta.transport slot 8. Removing exactly these additions
# reproduced prior projection 6fd2f8829a920d6e4264a102f995a28ccc5d3dc47b25c66eca98980ad5488ca7.
"""Verify packaged GWZ protocol IR matches the linked gwz-core schema."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA = ROOT.parent / "gwz-core" / "protocol" / "gwz.taut.py"
DEFAULT_IR = ROOT / "src" / "gwz" / "protocol" / "generated" / "gwz.ir.json"
# This pin exists to catch gwz-log reshaping an OLDER message; it is not a
# freeze on additive growth. Moved deliberately on 2026-09-03 by DR-1 ship (1)
# W1 (gwz-dev dev-docs/GwzM5-8DR1-WarnOrRefuse-Charter.md §3.7), which adds
# MergeRequest.filesystem_strict (slot 8), MergeResponse.crash_recovery
# (slot 11), the MergeCrashRecovery message, the MergeCrashRecoveryGap enum and
# EventKind.diagnostic (slot 8). Every pre-existing slot is unchanged, so the
# guard keeps working against gwz-log after the move.
#   was: sha256:d0c205c8767f8d54d32ead2f676a05077d849f6a12278d9de52b3c132c3c9372
#
# Moved deliberately again on 2026-09-04 following gwz-core's M5d step (3)
# (gwz-dev dev-docs/GwzM5-8M5d-Charter.md §3/§10.2), which allocates exactly
# one more optional response field, MergeCrashRecovery.handles_ok (slot 4).
# No version bump, no record or catalog format change. `pre_log_projection`
# strips only `Log*` messages, so MergeCrashRecovery is inside the projection
# and this pin has to move with it. MEASURED additive, not assumed: the
# projection was rendered from the packaged IR on both trees and diffed -- the
# only delta is the one new `handles_ok` field object, and the previous pin
# below reproduced exactly on the pre-regeneration tree.
#   was: sha256:7a66e301c5c0147a12c59b2cddb6f2ebc1515ef4d65297ec53c3b312a3769697
#
# Moved deliberately again on 2026-09-05 by LCM1.0c (gwz-dev
# dev-docs/GwzLocalCloneDesign.md §7, GwzLocalClonePlan.md §3 "1.0c"), which
# allocates the local clone family surface: ActionKind.clone_local_workspace
# (27) and local_family (28), the LocalCloneMode and LocalFamilyOp enums, the
# CloneLocalWorkspaceRequest/Response and LocalFamilyRequest/Response
# messages, their two GwzCore service methods, and the optional
# MergeRequest.local_source_name (slot 9). `pre_log_projection` strips only
# `Log*` items, so all of these are inside the projection and the pin moves
# with them. MEASURED additive, not assumed: gwz-core's own
# protocol/check_log_additive.py rendered the projection on both trees and
# diffed them -- 242 added lines, 0 removed, every added object one of the
# items above -- and the previous pin reproduced exactly on the pre-allocation
# schema (gwz-core 87207c2). The two pins are one fingerprint of one schema.
#   was: sha256:71bf6b9223ba6d2b4d12049e425e567254ca79396d67922be737c86c6dd97a40
#
# Moved deliberately again on 2026-09-05 by LCM1.0c follow-up 2 (gwz-dev
# dev-docs/GwzLocalCloneDesign.md revision 9 §7 and §11 items 11-13, the
# operator's rulings on the LCM1.0c checkpoint's §7 questions 1-3), which
# allocates CloneLocalWorkspaceRequest.copy_source (optional, tag 6),
# LocalFamilyResponse.members (tag 2) with its LocalFamilyMemberEntry message
# and the LocalMemberKind / LocalMemberState / LocalObservedState enums, and
# GwzErrorCode.unknown_local (62). `pre_log_projection` strips only `Log*`
# items, so all of these are inside the projection and the pin moves with
# them. MEASURED additive, not assumed: gwz-core's own
# protocol/check_log_additive.py rendered the projection on both trees and
# diffed them -- 128 added lines, 0 removed, 5 hunks, every added object one
# of the items above -- and the previous pin reproduced exactly on the
# pre-allocation schema (gwz-core 0d7b53d). The three pins (this one,
# gwz-core protocol/check_log_additive.py and src/tests/test_log_protocol.py)
# are one fingerprint of one schema.
#   was: sha256:3c34bd741b32f366f63928211eec83c920b5b0ca0ed1d847447f4d3428c22031
#
# Moved deliberately again on 2026-09-06 by LCM1.0c follow-up 3 (the
# operator's cross-driver ruling 3 of 2026-09-06, gwz-dev
# dev-docs/GwzLocalClone-LCM1.0c-Checkpoint.md §12, GwzLocalCloneDesign.md
# §7/§8.1), which allocates exactly one more optional response field,
# LocalFamilyResponse.root_path (tag 3): the family root's path, which a
# driver joins with each member's root-relative `path`. `pre_log_projection`
# strips only `Log*` items, so it is inside the projection and the pin moves
# with it. MEASURED additive, not assumed: gwz-core's own
# protocol/check_log_additive.py rendered the projection on both trees and
# diffed them -- 11 added lines, 0 removed, 1 hunk, the one `root_path` field
# object -- and the previous pin reproduced exactly on the pre-allocation
# schema (gwz-core 7e962d2). The three pins are one fingerprint of one schema.
#   was: sha256:26f0d16ffebdcdc26bbbe682a6347688781cd202694333dbb0c066d087fb6b4e
#
# Moved deliberately again on 2026-09-06 by LCM1.1 fix 1 (lane C, gwz-dev
# dev-docs/GwzLocalClone-LCM1.0c-Checkpoint.md §14; GwzLocalCloneDesign.md
# §4, §4.0, §4.1, §12), which allocates exactly four more GwzErrorCode
# members for the local-create outcomes LCM1.1's wiring had folded into
# unsupported_operation and io_error: unsupported_source_layout (63),
# copy_failed (64), source_drift (65) and destination_incomplete (66). No
# message, field or slot changed. MEASURED additive, not assumed: gwz-core's
# own protocol/check_log_additive.py rendered the projection on both trees
# and diffed them -- 4 added lines, 0 removed, 3 hunks, the four enum members
# as map keys -- and the previous pin reproduced exactly on the
# pre-allocation schema (gwz-core 81fcaf2). The three pins are one
# fingerprint of one schema.
#   was: sha256:2eca6469ed1281e77a95f1e419aa4065002aa94c77507a73ada6f6f9c8bb5503
#
# Moved deliberately again on 2026-09-06 by LCM1.2 (lane C, gwz-dev
# dev-docs/GwzLocalClone-LCM1.0c-Checkpoint.md §16; GwzLocalCloneDesign.md
# §6, §6.2, §12), which allocates exactly two more GwzErrorCode members for
# the family-merge import outcomes: pairing_mismatch (67) and
# import_incomplete (68). No message, field or slot changed. MEASURED
# additive, not assumed: gwz-core's own protocol/check_log_additive.py
# rendered the projection on both trees and diffed them -- 2 added lines, 0
# removed, 2 hunks, the two enum members as map keys -- and the previous pin
# reproduced exactly on the pre-allocation schema (gwz-core 63f1332). The
# three pins are one fingerprint of one schema.
#   was: sha256:0a173de982aaa93225e26581d678b4722356afc967fb4543de531708900cf981
#
# Moved deliberately again on 2026-09-06 by LCM2.1/LCM2.2 (lane C, gwz-dev
# dev-docs/GwzLocalClone-LCM1.0c-Checkpoint.md §17; GwzLocalCloneDesign.md
# §5, §5.1, §5.2, §12), which allocates exactly three more GwzErrorCode
# members for the ordinary-disposal outcomes: unwaived_hazard (69),
# unknown_evidence (70) and disposal_incomplete (71). No message, field or
# slot changed. MEASURED additive, not assumed: gwz-core's own
# protocol/check_log_additive.py rendered the projection on both trees and
# diffed them -- 3 added lines, 0 removed, 2 hunks, the three enum members as
# map keys -- and the previous pin reproduced exactly on the pre-allocation
# schema (gwz-core 6d1a28e). The three pins are one fingerprint of one
# schema.
#   was: sha256:ba55594fa54123b865e06eb4bedfbf1eba4c9f52467a468831f9b699df0763a2
# Debt recovery adds only GwzCore.resolve_forall_targets using existing messages.
# Removing that method reproduces the prior e99ce51a85b439fb03bb43df5beb3a33156048b8212d3f2fc609ba2db163db32 pin exactly.
PRE_LOG_WIRE_FINGERPRINT = (
    # Moved deliberately on 2026-09-12 by the URL-scheme feature (gwz-dev
    # dev-docs/GwzUrlSchemePlan.md §2.7, step 1.2), which adds exactly: enum
    # UrlScheme (manifest=0, ssh=1, https=2), enum UrlSchemeSource (default=0,
    # request=1, workspace=2), message MemberUrlResolution (tags 1-6), optional
    # TransportOptions.url_scheme (tag 3), optional MemberResponse.url_resolution
    # (tag 12) and GwzErrorCode.url_scheme_unavailable (72). `pre_log_projection`
    # strips only `Log*` items, so all of these are inside the projection and the
    # pin moves with them. MEASURED additive, not assumed: gwz-core's
    # protocol/check_log_additive.py rendered the projection on both trees and
    # diffed them -- 113 added lines, 0 removed lines; the previous pin
    # reproduced exactly on the pre-change tree (gwz-core 200be4e).
    #   was: sha256:8aa25038218daf2d085b62bb37fb4438afd06bb77628746dac80efe53a56e76c
    #
    # Moved deliberately again on 2026-09-14 by the push plan (gwz-dev
    # dev-docs/GwzUrlSchemePushPlan.md D7, step 3.2), which adds exactly: enum
    # RemoteCheck (changed=0, always=1) and optional PushRequest.remote_check
    # (tag 4). `pre_log_projection` strips only `Log*` items, so both are inside
    # the projection and the pin moves with them. MEASURED additive, not assumed:
    # gwz-core's protocol/check_log_additive.py rendered the projection on both
    # trees and diffed them -- 18 added lines, 0 removed lines; the previous pin
    # reproduced exactly on the pre-change tree (gwz-core c9c7a98).
    #   was: sha256:111103e545198a90e1348460713653f8bcfa59122aba54ef3f7437a1174a6ba5
    #
    # Moved deliberately again on 2026-09-17 by GwzLaneCleanFixes R20/R21
    # (gwz-core dev-docs/GwzLaneCleanFixes.md §3.6), which adds exactly four
    # optional fields: CloneLocalWorkspaceRequest.owner (tag 8) and
    # .wait_seconds (tag 9), LocalFamilyRequest.wait_seconds (tag 6), and
    # LocalFamilyMemberEntry.owner (tag 7). `pre_log_projection` strips only
    # `Log*` items, so all four are inside the projection and the pin moves
    # with them. The reserved CloneLocalWorkspaceRequest tag 7 stays reserved.
    # MEASURED additive, not assumed, and measured here rather than taken on
    # gwz-core's word: removing exactly those four field objects from this
    # driver's own packaged IR, through this driver's own projection,
    # reproduced the previous pin below exactly.
    #   was: sha256:6262b4b4d06c07b9ea7fa2d432c3921899f901bebaeeab006b6c4cd9e023c1f5
    # Moved deliberately again on 2026-09-18 by GwzOpenDecisions D1 and D3,
    # which add exactly two optional fields: MergeRequest.wait_seconds (tag
    # 10), R21's `--wait <secs>` carried to `gwz merge --remote <name>`, and
    # MemberEntry.note (tag 6), why a member an `ls` listing reports as
    # unmaterialized is not on disk. `pre_log_projection` strips only `Log*`
    # items, so both are inside the projection and the pin moves with them.
    # MemberEntry.materialized (tag 4) keeps its tag, type and required-ness.
    # MEASURED additive, not assumed, and measured here rather than taken on
    # gwz-core's word: removing MemberEntry.note alone from this driver's own
    # packaged IR, through this driver's own projection, reproduced
    # sha256:d630cf220ef9ef16237c984dfd944bf08b5ad49b119d2bec3b6cbeb07e36e8ea
    # (gwz-core's D1-only pin), and removing both reproduced the previous pin
    # below exactly.
    #   was: sha256:02eccee9bf22debd925446bc21732c8d36178eb3c222377ad83883e62ab2acf7
    #
    # Moved deliberately again on 2026-09-18 by the `gwz fetch` verb (gwz-cli
    # dev-docs/GwzFetchPlan.md step 1.1), which allocates that verb's whole
    # surface and nothing else: ActionKind.fetch (the next additive slot, 30),
    # the FetchResult enum, the FetchRepoSummary, FetchRequest and
    # FetchResponse messages, and the GwzCore.fetch service method.
    # `pre_log_projection` strips only `Log*` items, so all of them are inside
    # the projection and the pin moves with them. No existing message, field,
    # slot, enum or method changed. MEASURED additive, not assumed, and
    # measured here rather than taken on gwz-core's word: removing exactly
    # those three messages, that one enum, that one ActionKind member and that
    # one service method from this driver's own packaged IR, through this
    # driver's own projection, reproduced the previous pin below exactly.
    #   was: sha256:cb059717cc1f306602f74a571ec7c1964de9df56ce319a7afee734e6a784675a
    #
    # Moved deliberately again on 2026-09-18 by the 1.0.17 documentation
    # review remediation (gwz-cli dev-docs/history/GwzRelease1017Docs-RemPlan.md,
    # findings S-P2-1 and C-P2-3), which gives a `--dry-run` fetch row a token
    # of its own: it adds exactly one enum member, FetchResult.planned, at the
    # next additive slot 4. `gwz fetch` is unreleased, so no shipped consumer
    # has seen this enum. No existing message, field, slot, enum member or
    # method changed. MEASURED additive, not assumed, and measured here rather
    # than taken on gwz-core's word: removing exactly that one enum member
    # from this driver's own packaged IR, through this driver's own
    # projection, reproduced the previous pin below exactly.
    #   was: sha256:4b6cf3fd9fb9d0a9338a7a25aa305435eb01ef9219f4ad80b0dad705d4301ee6
    #
    # Python session v2 (2026-09-24) adds only GwzErrorCode.cancelled (73) and
    # transport_record_limit (74). The projection removes exactly those members
    # before comparing with the existing historical pin, as gwz-core's
    # protocol/check_log_additive.py does. MEASURED: with those two members
    # removed, this driver's packaged IR reproduces the pin below exactly.
    #
    # S7.1 (1.1.0) step C2.2 (2026-10-16) follows gwz-core's C2.1, which adds
    # OperationPolicy.max_retries (tag 9) and TransportObservation.endpoint_id
    # (9), connection_id (10), stream_id (11) and reused (12), each MISSING_OK.
    # The projection removes exactly those five field objects, as gwz-core's
    # protocol/check_log_additive.py does. MEASURED here rather than taken on
    # gwz-core's word: with them removed, this driver's packaged IR reproduces
    # the pin below exactly; unprojected it fingerprints as sha256:cbfdfbcb....
    #
    # Plan step 2.2 (2026-10-25) follows gwz-core's: the `cli` placement and the
    # embedded message join the ordinary protocol (TransportPlacement,
    # TransportOptions.placement and .endpoint_path_base, RequestMeta and
    # ResponseMeta .transport_message, the five TransportCapabilitiesResponse
    # extras), each MISSING_OK, and the schema composes the transport owner's 42
    # declarations. The projection removes exactly these, as gwz-core's
    # protocol/check_log_additive.py does; MEASURED here: with them removed this
    # driver's packaged IR reproduces the pin below exactly, and unprojected it
    # fingerprints as sha256:1001a0b8....
    #
    # Plan step 2.2b (2026-10-31) follows gwz-core's 08ce3de2 and 9359a180, which
    # append the core session's operation service: methods operation.response,
    # operation.cancel, operation.release and session.close; enums SessionMode and
    # LogVerb (LogVerb leaves with the `Log` prefix rule); the eleven messages in
    # S2_2B_MESSAGES; the MISSING_OK TransportCapabilitiesResponse.cancellation
    # (tag 8); and GwzErrorCode 77 to 86 after capacity (76). The pin is NOT moved.
    # MEASURED here rather than taken on gwz-core's word: the regenerated IR differs
    # from the previous packaged IR only by those additions (nothing removed or
    # changed; the two removed diff lines are a trailing comma after capacity: 76),
    # and with S2_2B_* removed this driver's packaged IR reproduces the pin below
    # exactly; unprojected it fingerprints as sha256:5a368034....
    #
    # Plan step 2.3g2 (2026-11-05) follows gwz-core's, which appends the one
    # SessionLimits message (the session handshake's limits). The pin is NOT moved:
    # S2_3G2_MESSAGES is removed by name beside S2_2B_*, as gwz-core's
    # protocol/check_log_additive.py SERVER_MESSAGES does. The regenerated IR
    # differs from the previous packaged IR only by that message.
    "sha256:4d377a496c8905293b5e9b53392b70867cf6dafccbb623841a623dbd2d555f14"
)

# What gwz-core's schema composes from gwz-transport's export (plan step 2.2): the
# owner's declarations, none of them GWZ's own.
OWNER_ENUMS = (
    "MessageKind", "EndpointRole", "Scheme", "AuthPolicy", "GitService", "IdentityMode",
    "ErrorCode", "SetupFailureCause", "HelperFailureCause", "CapacityCause", "CapacitySignal",
    "Effect", "Disposition", "AuthMethod", "NativeSource", "NativeScheme", "NativeObservation",
    "NativeMechanism",
)
OWNER_MESSAGES = (
    "NativeFacts", "Limits", "Bind", "Bound", "RetryAttempt", "CapacityDetail", "FailureDetail",
    "Failure", "Destination", "Identity", "Deadlines", "Open", "CheckIdentity", "IdentityChecked",
    "Facts", "Opened", "Data", "Window", "Barrier", "EndWrite", "Close", "Closed", "Cancel",
    "Envelope",
)
# The members plan step 2.2 added to the ordinary protocol: message, then (field,
# tag, type). The projection removes exactly these.
def _enum_list(name):
    return {"k": "list", "elem": {"k": "enum", "name": name}}


PLACEMENT_ADDITIONS = (
    (
        "TransportOptions",
        (
            ("placement", 4, {"k": "enum", "name": "TransportPlacement"}),
            ("endpoint_path_base", 5, {"k": "scalar", "scalar": "str"}),
        ),
    ),
    ("RequestMeta", (("transport_message", 10, {"k": "msg", "name": "Envelope"}),)),
    ("ResponseMeta", (("transport_message", 9, {"k": "msg", "name": "Envelope"}),)),
    (
        "TransportCapabilitiesResponse",
        (
            ("message_versions", 3, {"k": "list", "elem": {"k": "scalar", "scalar": "int"}}),
            ("placements", 4, _enum_list("TransportPlacement")),
            ("schemes", 5, _enum_list("Scheme")),
            ("auth_policies", 6, _enum_list("AuthPolicy")),
            ("message_limits", 7, {"k": "msg", "name": "Limits"}),
        ),
    ),
)

# The members S7.1 (1.1.0) step C2 added to the ordinary protocol: message,
# then (field, tag, scalar kind). The projection removes exactly these.
C2_ADDITIONS = (
    ("OperationPolicy", (("max_retries", 9, "int"),)),
    (
        "TransportObservation",
        (
            ("endpoint_id", 9, "str"),
            ("connection_id", 10, "str"),
            ("stream_id", 11, "int"),
            ("reused", 12, "bool"),
        ),
    ),
)


# The surface step 2.2b (gwz-core 08ce3de2, 9359a180) added: the core session's
# operation service. Whole new methods, enums and messages removed by name, the one
# MISSING_OK TransportCapabilitiesResponse.cancellation (tag 8), and GwzErrorCode 77
# to 86 appended after capacity (76). LogVerb leaves with the `Log` prefix rule.
S2_2B_METHODS = {"operation.response", "operation.cancel", "operation.release", "session.close"}
S2_2B_ENUMS = {"SessionMode"}
S2_2B_MESSAGES = {
    "SessionCall", "SessionReply", "SessionError", "OperationResultRequest",
    "OperationResponseRequest", "OperationCancelRequest", "OperationReleaseRequest",
    "SessionCloseRequest", "CleanupReport", "OperationReleaseResponse", "TransportLaneFrame",
}
# The surface step 2.3g2 (gwz-core) added: the session handshake's limits message.
# Removed by name like S2_2B_MESSAGES; mirrors protocol/check_log_additive.py's
# SERVER_MESSAGES.
S2_3G2_MESSAGES = {"SessionLimits"}
S2_2B_CODES = (
    ("transport_session_full", 77), ("operation_expired", 78), ("server_unavailable", 79),
    ("server_version_mismatch", 80), ("server_environment_mismatch", 81),
    ("server_peer_refused", 82), ("server_address_refused", 83),
    ("server_listener_refused", 84), ("server_session_closed", 85),
    ("server_destination_refused", 86),
)


def main() -> int:
    args = parse_args()
    schema = args.schema.resolve()
    packaged_ir = args.ir.resolve()
    if not schema.exists():
        fail(f"schema not found: {schema}")
    if not packaged_ir.exists():
        fail(f"packaged IR not found: {packaged_ir}")

    expected = export_schema_ir(schema)
    actual = json.loads(packaged_ir.read_text(encoding="utf-8"))
    expected_fingerprint = fingerprint(expected)
    actual_fingerprint = fingerprint(actual)
    if actual != expected:
        print("check_protocol_drift: packaged gwz.ir.json does not match gwz-core schema", file=sys.stderr)
        print(f"  schema:      {schema}", file=sys.stderr)
        print(f"  packaged IR: {packaged_ir}", file=sys.stderr)
        print(f"  expected:    {expected_fingerprint}", file=sys.stderr)
        print(f"  actual:      {actual_fingerprint}", file=sys.stderr)
        print("  run: python scripts/regen_protocol.py", file=sys.stderr)
        return 1

    pre_log_fingerprint = fingerprint(pre_log_projection(ir_version_1(actual)))
    if pre_log_fingerprint != PRE_LOG_WIRE_FINGERPRINT:
        print("check_protocol_drift: gwz-log changed a pre-existing wire shape", file=sys.stderr)
        print(f"  expected: {PRE_LOG_WIRE_FINGERPRINT}", file=sys.stderr)
        print(f"  actual:   {pre_log_fingerprint}", file=sys.stderr)
        return 1

    print(f"check_protocol_drift: OK {actual_fingerprint}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--ir", type=Path, default=DEFAULT_IR)
    return parser.parse_args()


def export_schema_ir(schema: Path) -> dict[str, Any]:
    add_local_taut_to_path()
    try:
        from taut.ir.export import schema_json
        from taut.ir.load import load_schema
    except ImportError as exc:
        fail(f"cannot import taut-proto: {exc}")
    return schema_json(load_schema(schema))


def add_local_taut_to_path() -> None:
    local_taut = ROOT.parent / "taut" / "src"
    if local_taut.exists():
        sys.path.insert(0, str(local_taut))
    os.environ.setdefault("SETUPTOOLS_SCM_PRETEND_VERSION", "0.0.0")
    os.environ.setdefault("SETUPTOOLS_SCM_PRETEND_VERSION_FOR_TAUT_PROTO", "0.0.0")


def ir_version_1(value: dict[str, Any]) -> dict[str, Any]:
    """The IR version 1 document of an IR version 2 export that declares no option.

    taut v0.10.0 exports IR version 2, which adds option maps (`options` at every
    level, `member_options` on enums) and their effective values (`effective` on the
    file and on each message). They carry no wire shape, and the pre-log pin was
    taken over version 1, so the projection starts from version 1. A schema that
    declares an option is refused, not stripped: adopting taut options is a
    deliberate change to this check.
    """
    if value.get("version") != 2:
        fail(f"expected taut IR version 2, got {value.get('version')!r}")
    document = json.loads(json.dumps(value))
    document["version"] = 1
    nodes = [("the file", document)]
    nodes += [(f"enum {enum['name']}", enum) for enum in document["enums"]]
    nodes += [(f"message {message['name']}", message) for message in document["messages"]]
    nodes += [
        (f"field {message['name']}.{field['name']}", field)
        for message in document["messages"]
        for field in message["fields"]
    ]
    nodes += [(f"service {service['name']}", service) for service in document["services"]]
    nodes += [
        (f"method {service['name']}.{method['name']}", method)
        for service in document["services"]
        for method in service["methods"]
    ]
    for where, node in nodes:
        options = node.pop("options", {})
        member_options = node.pop("member_options", {})
        node.pop("effective", None)
        if options or any(member_options.values()):
            fail(f"{where} declares taut options, which this check predates")
    return document


def fingerprint(value: dict[str, Any]) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def pre_log_projection(value: dict[str, Any]) -> dict[str, Any]:
    """Strip only S2.0 additions so every older message/slot is fingerprinted."""
    projected = json.loads(json.dumps(value))
    projected["messages"] = [
        message for message in projected["messages"] if not message["name"].startswith("Log")
    ]
    projected["enums"] = [
        enum for enum in projected["enums"] if not enum["name"].startswith("Log")
    ]
    actions = next(enum for enum in projected["enums"] if enum["name"] == "ActionKind")
    if actions["members"].pop("log", None) != 26:
        fail("ActionKind.log must occupy the next additive slot 26")
    service = next(service for service in projected["services"] if service["name"] == "GwzCore")
    service["methods"] = [
        method for method in service["methods"] if method["name"] not in {"log", "log.output"}
    ]
    # Step 2.2b's four session methods: require all, then remove exactly them.
    present_methods = {method["name"] for method in service["methods"]} & S2_2B_METHODS
    if present_methods != S2_2B_METHODS:
        raise ValueError(f"GwzCore must declare the session methods {sorted(S2_2B_METHODS)}")
    service["methods"] = [
        method for method in service["methods"] if method["name"] not in S2_2B_METHODS
    ]
    # Step 2.2b's whole enums and messages, removed by name after checking each is there.
    for kind, names in (
        ("enums", S2_2B_ENUMS), ("messages", S2_2B_MESSAGES), ("messages", S2_3G2_MESSAGES),
    ):
        present = {item["name"] for item in projected[kind]} & names
        if present != names:
            raise ValueError(f"the schema must declare the session {kind} {sorted(names - present)}")
        projected[kind] = [item for item in projected[kind] if item["name"] not in names]
    capabilities = next(
        m for m in projected["messages"] if m["name"] == "TransportCapabilitiesResponse"
    )
    cancellation = {"name": "cancellation", "tag": 8,
                    "type": {"k": "scalar", "scalar": "bool"},
                    "optional": "missing_ok", "transient": False, "merge": None}
    added = [f for f in capabilities["fields"] if f["name"] == "cancellation"]
    if added != [cancellation]:
        raise ValueError("TransportCapabilitiesResponse.cancellation must be the MISSING_OK bool at tag 8")
    capabilities["fields"].remove(added[0])
    # Invocation context adds one request field and one message. Keep the
    # historical projection honest by accepting only that exact allocation.
    invocation = {
        "name": "invocation", "tag": 9,
        "type": {"k": "msg", "name": "InvocationContext"},
        "optional": True, "transient": False, "merge": None,
    }
    request_meta = next(message for message in projected["messages"] if message["name"] == "RequestMeta")
    added = [field for field in request_meta["fields"] if field["name"] == "invocation"]
    if added != [invocation]:
        raise ValueError("RequestMeta.invocation must be the optional InvocationContext at tag 9")
    request_meta["fields"].remove(added[0])
    contexts = [message for message in projected["messages"] if message["name"] == "InvocationContext"]
    expected_context = {
        "name": "InvocationContext",
        "fields": [{
            "name": "caller_cwd", "tag": 1,
            "type": {"k": "scalar", "scalar": "str"},
            "optional": False, "transient": False, "merge": None,
        }],
        "next_id": None, "reserved_names": [], "reserved_tags": [],
    }
    if contexts != [expected_context]:
        raise ValueError("InvocationContext must contain only caller_cwd at tag 1")
    projected["messages"].remove(contexts[0])

    # Lock-difference reasons add one response field and one closed enum.
    reasons = [enum for enum in projected["enums"] if enum["name"] == "LockDifferenceReason"]
    expected_reasons = {
        "name": "LockDifferenceReason",
        "members": {
            "dirty_worktree": 0, "commit": 1, "branch": 2,
            "attachment": 3, "missing_lock_entry": 4,
            "unavailable_observations": 5,
        },
    }
    if reasons != [expected_reasons]:
        raise ValueError("LockDifferenceReason must retain its six assigned values")
    projected["enums"].remove(reasons[0])
    lock_difference_reasons = {
        "name": "lock_difference_reasons", "tag": 11,
        "type": {"k": "list", "elem": {"k": "enum", "name": "LockDifferenceReason"}},
        "optional": True, "transient": False, "merge": None,
    }
    member_response = next(message for message in projected["messages"] if message["name"] == "MemberResponse")
    added = [field for field in member_response["fields"] if field["name"] == "lock_difference_reasons"]
    if added != [lock_difference_reasons]:
        raise ValueError("MemberResponse.lock_difference_reasons must be the optional tag-11 enum list")
    member_response["fields"].remove(added[0])

    # 2026-09-10 private-member policy adds exactly these optional booleans.
    # Removing them must reproduce the unchanged historical projection hash.
    for name, tag in (("MemberSpec", 8), ("RepoSyncRequest", 2)):
        message = next(m for m in projected["messages"] if m["name"] == name)
        added = [f for f in message["fields"] if f["name"] == "private"]
        expected = {"name": "private", "tag": tag,
                    "type": {"k": "scalar", "scalar": "bool"},
                    "optional": True, "transient": False, "merge": None}
        if added != [expected]:
            raise ValueError(f"{name}.private must be the optional boolean at tag {tag}")
        message["fields"].remove(added[0])
    # Python session v2 (2026-09-24) appends only two terminal codes,
    # GwzErrorCode.cancelled (73), transport_record_limit (74), and accepted
    # TR1.6 OQ5(a) credential_helper_timeout (75), and the capacity code
    # (76, operator decision 2026-10-13). Remove exactly
    # those members to retain the prior wire pin, as gwz-core's
    # protocol/check_log_additive.py does.
    error_codes = next(enum for enum in projected["enums"] if enum["name"] == "GwzErrorCode")
    for name, value in S2_2B_CODES:
        if error_codes["members"].pop(name, None) != value:
            raise ValueError(f"GwzErrorCode.{name} must occupy additive slot {value}")
    for name, value in (("cancelled", 73), ("transport_record_limit", 74),
                        ("credential_helper_timeout", 75), ("capacity", 76)):
        if error_codes["members"].pop(name, None) != value:
            raise ValueError(f"GwzErrorCode.{name} must occupy additive slot {value}")
    # S7.1 (1.1.0) step C2.2: the exact MISSING_OK fields gwz-core's C2.1 added.
    for message_name, additions in C2_ADDITIONS:
        message = next(m for m in projected["messages"] if m["name"] == message_name)
        for name, tag, scalar in additions:
            expected = {"name": name, "tag": tag,
                        "type": {"k": "scalar", "scalar": scalar},
                        "optional": "missing_ok", "transient": False, "merge": None}
            added = [f for f in message["fields"] if f["name"] == name]
            if added != [expected]:
                raise ValueError(
                    f"{message_name}.{name} must be the MISSING_OK {scalar} at tag {tag}"
                )
            message["fields"].remove(added[0])
    # Plan step 2.2: the placement and attachment members, then the owner's declarations.
    for message_name, additions in PLACEMENT_ADDITIONS:
        message = next(m for m in projected["messages"] if m["name"] == message_name)
        for name, tag, type_ in additions:
            expected = {"name": name, "tag": tag, "type": type_,
                        "optional": "missing_ok", "transient": False, "merge": None}
            added = [f for f in message["fields"] if f["name"] == name]
            if added != [expected]:
                raise ValueError(f"{message_name}.{name} must be the MISSING_OK field at tag {tag}")
            message["fields"].remove(added[0])
    placement = next((e for e in projected["enums"] if e["name"] == "TransportPlacement"), None)
    if placement is None or placement["members"] != {"local": 1, "cli": 2}:
        raise ValueError("TransportPlacement must be local=1, cli=2")
    for kind, names in (("enums", {*OWNER_ENUMS, "TransportPlacement"}), ("messages", set(OWNER_MESSAGES))):
        present = {item["name"] for item in projected[kind]}
        if not names <= present:
            raise ValueError(f"the composed owner declarations are missing {sorted(names - present)}")
        projected[kind] = [item for item in projected[kind] if item["name"] not in names]
    return projected


def fail(message: str) -> None:
    print(f"check_protocol_drift: error: {message}", file=sys.stderr)
    raise SystemExit(1)


if __name__ == "__main__":
    raise SystemExit(main())
