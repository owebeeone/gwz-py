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
"""S2.0 protocol parity for the streamed unified commit log."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from copy import deepcopy
from pathlib import Path

from taut.wire import codec as wire_codec

from gwz.protocol import generated
from gwz.protocol.codec import decode_message, encode_message, from_wire, schema, to_wire


# Guards gwz-log against reshaping an OLDER message; additive growth moves it.
# Moved deliberately on 2026-09-03 by DR-1 ship (1) W1 (gwz-dev
# dev-docs/GwzM5-8DR1-WarnOrRefuse-Charter.md §3.7), which adds
# MergeRequest.filesystem_strict (slot 8), MergeResponse.crash_recovery
# (slot 11), MergeCrashRecovery, MergeCrashRecoveryGap and
# EventKind.diagnostic (slot 8). No pre-existing slot changed. Kept identical
# to gwz-core protocol/check_log_additive.py and
# scripts/check_protocol_drift.py.
#   was: d0c205c8767f8d54d32ead2f676a05077d849f6a12278d9de52b3c132c3c9372
#
# Moved deliberately again on 2026-09-04 following gwz-core's M5d step (3)
# (gwz-dev dev-docs/GwzM5-8M5d-Charter.md §3/§10.2), which adds exactly one
# optional field, MergeCrashRecovery.handles_ok (slot 4). No version bump and
# no pre-existing slot changed. The projection strips only `Log*`, so
# MergeCrashRecovery is inside it and this pin moves with the field.
#   was: 7a66e301c5c0147a12c59b2cddb6f2ebc1515ef4d65297ec53c3b312a3769697
#
# ESCAPED DEFECT, repaired 2026-09-05 by LCM1.0c follow-up 2: LCM1.0c
# (gwz-py afcd5a3, 2026-09-05) moved scripts/check_protocol_drift.py to the
# local-clone allocation's fingerprint 3c34bd74... but left this pin on the
# pre-LCM1.0c value, so this test was RED on every clean tree from afcd5a3
# until now. Because the pin below is the fingerprint of the follow-up 2
# schema, the LCM1.0c move is folded into this one: both allocations
# (LCM1.0c -- ActionKind 27/28, LocalCloneMode, LocalFamilyOp, the four
# local-family messages, the two service methods, MergeRequest
# .local_source_name (slot 9); follow-up 2 -- CloneLocalWorkspaceRequest
# .copy_source (tag 6), LocalFamilyResponse.members (tag 2) with
# LocalFamilyMemberEntry and the LocalMemberKind / LocalMemberState /
# LocalObservedState enums, GwzErrorCode.unknown_local (62)) were MEASURED
# additive on both trees by gwz-core's protocol/check_log_additive.py (242
# added / 0 removed, then 128 added / 0 removed). Kept identical to gwz-core
# protocol/check_log_additive.py and scripts/check_protocol_drift.py; every
# gwz-py fast suite that pins a protocol hash is listed in the LCM1.0c
# checkpoint record §11 so a move cannot skip one again.
#   was: 71bf6b9223ba6d2b4d12049e425e567254ca79396d67922be737c86c6dd97a40
#   (LCM1.0c's value, never pinned here: 3c34bd741b32f366f63928211eec83c920b5b0ca0ed1d847447f4d3428c22031)
#
# Moved deliberately again on 2026-09-06 by LCM1.0c follow-up 3 (operator
# ruling 3 of 2026-09-06, checkpoint record §12): LocalFamilyResponse
# .root_path (tag 3, optional), the family root's path a driver joins with
# each member's root-relative `path`. MEASURED additive on both trees by
# gwz-core's protocol/check_log_additive.py (11 added / 0 removed, the one
# field object). Kept identical to gwz-core protocol/check_log_additive.py
# and scripts/check_protocol_drift.py.
#   was: 26f0d16ffebdcdc26bbbe682a6347688781cd202694333dbb0c066d087fb6b4e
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
# fingerprint of one schema. Kept identical to gwz-core
# protocol/check_log_additive.py and scripts/check_protocol_drift.py.
#   was: 2eca6469ed1281e77a95f1e419aa4065002aa94c77507a73ada6f6f9c8bb5503
#
# Moved deliberately again on 2026-09-06 by LCM1.2 (lane C, gwz-dev
# dev-docs/GwzLocalClone-LCM1.0c-Checkpoint.md §16; GwzLocalCloneDesign.md
# §6, §6.2, §12), which allocates exactly two more GwzErrorCode members for
# the family-merge import outcomes: pairing_mismatch (67) and
# import_incomplete (68). No message, field or slot changed. MEASURED
# additive, not assumed: gwz-core's own protocol/check_log_additive.py
# rendered the projection on both trees and diffed them -- 2 added lines, 0
# removed, 2 hunks, the two enum members as map keys -- and the previous pin
# reproduced exactly on the pre-allocation schema (gwz-core 63f1332). Kept
# identical to gwz-core protocol/check_log_additive.py and
# scripts/check_protocol_drift.py.
#   was: 0a173de982aaa93225e26581d678b4722356afc967fb4543de531708900cf981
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
# schema (gwz-core 6d1a28e). Kept identical to gwz-core
# protocol/check_log_additive.py and scripts/check_protocol_drift.py.
#   was: ba55594fa54123b865e06eb4bedfbf1eba4c9f52467a468831f9b699df0763a2
# Debt recovery adds only GwzCore.resolve_forall_targets using existing messages.
# Removing that method reproduces the prior e99ce51a85b439fb03bb43df5beb3a33156048b8212d3f2fc609ba2db163db32 pin exactly.
# Moved deliberately on 2026-09-12 by the URL-scheme feature (gwz-dev
# dev-docs/GwzUrlSchemePlan.md §2.7, step 1.2), which adds exactly: enum
# UrlScheme (manifest=0, ssh=1, https=2), enum UrlSchemeSource (default=0,
# request=1, workspace=2), message MemberUrlResolution (tags 1-6), optional
# TransportOptions.url_scheme (tag 3), optional MemberResponse.url_resolution
# (tag 12) and GwzErrorCode.url_scheme_unavailable (72). The projection strips
# only `Log*` items, so all of these are inside it and the pin moves with them.
# MEASURED additive, not assumed: gwz-core's protocol/check_log_additive.py
# rendered the projection on both trees and diffed them -- 113 added lines,
# 0 removed lines; the previous pin reproduced exactly on the pre-change tree
# (gwz-core 200be4e).
#   was: 8aa25038218daf2d085b62bb37fb4438afd06bb77628746dac80efe53a56e76c
# Moved deliberately again on 2026-09-14 by the push plan (gwz-dev
# dev-docs/GwzUrlSchemePushPlan.md D7, step 3.2), which adds exactly: enum
# RemoteCheck (changed=0, always=1) and optional PushRequest.remote_check
# (tag 4). The projection strips only `Log*` items, so both are inside it and
# the pin moves with them. MEASURED additive, not assumed: gwz-core's
# protocol/check_log_additive.py rendered the projection on both trees and
# diffed them -- 18 added lines, 0 removed lines; the previous pin reproduced
# exactly on the pre-change tree (gwz-core c9c7a98).
#   was: 111103e545198a90e1348460713653f8bcfa59122aba54ef3f7437a1174a6ba5
# Moved deliberately again on 2026-09-17 by GwzLaneCleanFixes R20/R21 (gwz-core
# dev-docs/GwzLaneCleanFixes.md §3.6), which adds exactly four optional fields:
# CloneLocalWorkspaceRequest.owner (tag 8) and .wait_seconds (tag 9),
# LocalFamilyRequest.wait_seconds (tag 6) and LocalFamilyMemberEntry.owner
# (tag 7). The projection strips only `Log*` items, so all four are inside it
# and the pin moves with them. The reserved CloneLocalWorkspaceRequest tag 7
# stays reserved. MEASURED additive, not assumed, and measured on this driver's
# own packaged IR through its own projection: removing exactly those four field
# objects reproduced the previous pin below exactly. Kept identical to gwz-core
# protocol/check_log_additive.py and scripts/check_protocol_drift.py.
#   was: 6262b4b4d06c07b9ea7fa2d432c3921899f901bebaeeab006b6c4cd9e023c1f5
# Moved deliberately again on 2026-09-18 by GwzOpenDecisions D1 and D3, which
# add exactly two optional fields: MergeRequest.wait_seconds (tag 10), which
# carries GwzLaneCleanFixes R21's `--wait <secs>` to `gwz merge --remote
# <name>`, and MemberEntry.note (tag 6), which says why a member an `ls`
# listing reports as unmaterialized is not on disk. The projection strips only
# `Log*` items, so both are inside it and the pin moves with them.
# MemberEntry.materialized (tag 4) keeps its tag, type and required-ness; only
# what core computes for it changed, which the wire cannot see. MEASURED
# additive, not assumed, and measured on this driver's own packaged IR through
# its own projection: removing MemberEntry.note alone reproduced
# d630cf220ef9ef16237c984dfd944bf08b5ad49b119d2bec3b6cbeb07e36e8ea (gwz-core's
# D1-only pin) and removing both reproduced the previous pin below exactly.
# Kept identical to gwz-core protocol/check_log_additive.py and
# scripts/check_protocol_drift.py.
#   was: 02eccee9bf22debd925446bc21732c8d36178eb3c222377ad83883e62ab2acf7
# Moved deliberately again on 2026-09-18 by the `gwz fetch` verb (gwz-cli
# dev-docs/GwzFetchPlan.md step 1.1), which allocates that verb's whole surface
# and nothing else: ActionKind.fetch (the next additive slot, 30), the
# FetchResult enum, the FetchRepoSummary, FetchRequest and FetchResponse
# messages, and the GwzCore.fetch service method. The projection strips only
# `Log*` items, so all of them are inside it and the pin moves with them. No
# existing message, field, slot, enum or method changed. MEASURED additive, not
# assumed, and measured on this driver's own packaged IR through its own
# projection: removing exactly those three messages, that one enum, that one
# ActionKind member and that one service method reproduced the previous pin
# below exactly. Kept identical to gwz-core protocol/check_log_additive.py and
# scripts/check_protocol_drift.py.
#   was: cb059717cc1f306602f74a571ec7c1964de9df56ce319a7afee734e6a784675a
# Moved deliberately again on 2026-09-18 by the 1.0.17 documentation review
# remediation (gwz-cli dev-docs/history/GwzRelease1017Docs-RemPlan.md, findings S-P2-1
# and C-P2-3), which gives a `--dry-run` fetch row a token of its own: it adds
# exactly one enum member, FetchResult.planned, at the next additive slot 4.
# `gwz fetch` is unreleased, so no shipped consumer has seen this enum. No
# existing message, field, slot, enum member or method changed. MEASURED
# additive, not assumed, and measured on this driver's own packaged IR through
# its own projection: removing exactly that one enum member reproduced the
# previous pin below exactly. Kept identical to gwz-core
# protocol/check_log_additive.py and scripts/check_protocol_drift.py.
#   was: 4b6cf3fd9fb9d0a9338a7a25aa305435eb01ef9219f4ad80b0dad705d4301ee6
# Python session v2 (2026-09-24) adds only GwzErrorCode.cancelled (73) and
# transport_record_limit (74). The projection removes exactly those members
# before comparing with the existing historical pin, as gwz-core does.
PRE_LOG_WIRE_SHA256 = "4d377a496c8905293b5e9b53392b70867cf6dafccbb623841a623dbd2d555f14"


def _round_trip(message_name: str, value: object) -> None:
    payload = to_wire(value)
    encoded = wire_codec.encode(schema(), message_name, payload)
    assert from_wire(message_name, wire_codec.decode(schema(), message_name, encoded)) == value
    assert decode_message(message_name, encode_message(message_name, value)) == value


def _meta() -> generated.RequestMeta:
    return generated.RequestMeta(
        request_id="req-log",
        schema_version="gwz.protocol/v0",
        workspace=None,
        selection=None,
        policy=None,
        dry_run=None,
        attribution=None,
        transport=None,
        invocation=None,
        transport_message=None,
    )


def test_log_uses_a_shape_log_stream_instead_of_paged_responses() -> None:
    request = generated.LogRequest(
        meta=_meta(),
        workspace_cwd="gwz-py",
        operands=["main..HEAD"],
        explicit_pathspecs=["src"],
        options=generated.LogOptions(
            max_entries=25,
            since="2026-08-01",
            until=None,
            author="Author",
            grep="protocol",
            no_merges=True,
            first_parent=False,
            strict=True,
            coalesce=False,
            include_body=True,
        ),
        tagged=False,
    )
    _round_trip("LogRequest", request)

    methods = {method.name: method for method in schema().services["GwzCore"].methods}
    assert methods["log"].shape == "unary"
    assert methods["log.output"].shape == "log"
    assert {
        "LogRequest",
        "LogResponse",
        "LogEntry",
        "LogDegradation",
        "LogOutputRecord",
    } <= schema().messages.keys()
    assert generated.ActionKind.log.value == 26
    assert generated.ActionKind.merge.value == 25


def test_log_output_stream_discriminates_entries_and_degradations() -> None:
    identity = generated.GitObjectIdentity(
        name="Author",
        email="author@example.invalid",
        time_ms=1_727_000_000_000,
        timezone_offset_minutes=600,
    )
    entry_record = generated.LogOutputRecord(
        kind=generated.LogOutputRecordKind.entry,
        entry=generated.LogEntry(
            members=[
                generated.LogEntryMember(
                    member_id="mem_core",
                    member_path="gwz-core",
                    source_kind=generated.SourceKind.git,
                    commit="0123456789abcdef0123456789abcdef01234567",
                    parents=["1111111111111111111111111111111111111111"],
                )
            ],
            provenance=generated.LogMergeProvenance(
                kind=generated.LogMergeKind.marker,
                gwz_commit_id="01987b0c-2f75-7c4a-9a32-8fd22f7d7c91",
            ),
            author=identity,
            committer=identity,
            subject="Add log protocol",
            body="Protocol-only body",
            ordering_timestamp_ms=1_727_000_000_000,
            author_timestamp_seconds=1_727_000_000,
            committer_timestamp_seconds=1_727_000_000,
            ordering_timestamp_seconds=1_727_000_000,
            lossy=False,
        ),
        degradation=None,
    )
    _round_trip("LogOutputRecord", entry_record)

    extreme_entry = deepcopy(entry_record)
    assert extreme_entry.entry is not None
    extreme_entry.entry.ordering_timestamp_ms = None
    extreme_entry.entry.author_timestamp_seconds = -(2**63)
    extreme_entry.entry.committer_timestamp_seconds = 2**63 - 1
    extreme_entry.entry.ordering_timestamp_seconds = 2**63 - 1
    extreme_entry.entry.lossy = True
    _round_trip("LogOutputRecord", extreme_entry)

    degradation_record = generated.LogOutputRecord(
        kind=generated.LogOutputRecordKind.degradation,
        entry=None,
        degradation=generated.LogDegradation(
            member_id="@root",
            member_path=".",
            source_kind=generated.SourceKind.git,
            reason=generated.LogDegradationReason.snapshot_entry_missing,
            operand="+release",
            message="snapshots do not record the workspace root",
        ),
    )
    _round_trip("LogOutputRecord", degradation_record)


def _protocol_drift():
    script = Path(__file__).resolve().parents[2] / "scripts" / "check_protocol_drift.py"
    spec = importlib.util.spec_from_file_location("protocol_drift", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_log_addition_preserves_every_pre_existing_wire_shape_and_slot() -> None:
    ir_path = Path(generated.__file__).with_name("gwz.ir.json")
    # The pin was taken over IR version 1; the drift check's projection drops
    # version 2's option maps, which carry no wire shape.
    projected = _protocol_drift().ir_version_1(json.loads(ir_path.read_text(encoding="utf-8")))
    projected["messages"] = [m for m in projected["messages"] if not m["name"].startswith("Log")]
    projected["enums"] = [e for e in projected["enums"] if not e["name"].startswith("Log")]
    actions = next(e for e in projected["enums"] if e["name"] == "ActionKind")["members"]
    assert actions.pop("log") == 26
    service = next(s for s in projected["services"] if s["name"] == "GwzCore")
    drift = _protocol_drift()
    service["methods"] = [m for m in service["methods"] if m["name"] not in {"log", "log.output"}]
    # Plan step 2.2b (gwz-core 08ce3de2, 9359a180) appends the core session's operation
    # service; remove exactly the objects check_protocol_drift.py's S2_2B_* name, after
    # requiring each to be present. The pin is not moved.
    assert {m["name"] for m in service["methods"]} >= drift.S2_2B_METHODS
    service["methods"] = [m for m in service["methods"] if m["name"] not in drift.S2_2B_METHODS]
    # Plan step 2.3g2 appends the SessionLimits handshake message (S2_3G2_MESSAGES).
    for kind, names in (
        ("enums", drift.S2_2B_ENUMS),
        ("messages", drift.S2_2B_MESSAGES),
        ("messages", drift.S2_3G2_MESSAGES),
    ):
        assert {i["name"] for i in projected[kind]} >= names
        projected[kind] = [i for i in projected[kind] if i["name"] not in names]
    capabilities = next(m for m in projected["messages"] if m["name"] == "TransportCapabilitiesResponse")
    added = [f for f in capabilities["fields"] if f["name"] == "cancellation"]
    assert [(f["tag"], f["optional"], f["type"]) for f in added] == [
        (8, "missing_ok", {"k": "scalar", "scalar": "bool"})
    ]
    capabilities["fields"].remove(added[0])
    # Caller context is additive request metadata.  Remove both the field and
    # its message to reproduce the pre-invocation projection this log guard owns.
    projected["messages"] = [
        m for m in projected["messages"] if m["name"] != "InvocationContext"
    ]
    request_meta = next(m for m in projected["messages"] if m["name"] == "RequestMeta")
    request_meta["fields"] = [
        field for field in request_meta["fields"] if field["name"] != "invocation"
    ]
    projected["enums"] = [
        enum for enum in projected["enums"] if enum["name"] != "LockDifferenceReason"
    ]
    member_response = next(m for m in projected["messages"] if m["name"] == "MemberResponse")
    member_response["fields"] = [
        field
        for field in member_response["fields"]
        if field["name"] != "lock_difference_reasons"
    ]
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
    # Session v2 appends cancelled (73) and transport_record_limit (74);
    # accepted credential helpers append credential_helper_timeout (75), and
    # the capacity code takes 76 (operator decision 2026-10-13).
    # Require their exact slots, then remove only these additive members to
    # retain the historical wire pin, matching check_protocol_drift.py.
    error_codes = next(enum for enum in projected["enums"] if enum["name"] == "GwzErrorCode")
    for name, value in drift.S2_2B_CODES:
        if error_codes["members"].pop(name, None) != value:
            raise ValueError(f"GwzErrorCode.{name} must occupy additive slot {value}")
    for name, value in (("cancelled", 73), ("transport_record_limit", 74),
                        ("credential_helper_timeout", 75), ("capacity", 76)):
        if error_codes["members"].pop(name, None) != value:
            raise ValueError(f"GwzErrorCode.{name} must occupy additive slot {value}")
    # S7.1 (1.1.0) step C2 adds OperationPolicy.max_retries (tag 9) and the
    # four TransportObservation receipts (tags 9 to 12), all MISSING_OK.
    # Require the exact slots, then remove only them, matching
    # check_protocol_drift.py.
    for message_name, additions in (
        ("OperationPolicy", {"max_retries": 9}),
        (
            "TransportObservation",
            {"endpoint_id": 9, "connection_id": 10, "stream_id": 11, "reused": 12},
        ),
    ):
        message = next(m for m in projected["messages"] if m["name"] == message_name)
        for name, tag in additions.items():
            added = [f for f in message["fields"] if f["name"] == name]
            assert [(f["tag"], f["optional"]) for f in added] == [(tag, "missing_ok")]
            message["fields"].remove(added[0])
    # Plan step 2.2 adds the placement and the embedded message (all MISSING_OK) and composes the transport owner's
    # declarations; remove exactly those, matching check_protocol_drift.py, whose lists these are.
    for message_name, additions in drift.PLACEMENT_ADDITIONS:
        message = next(m for m in projected["messages"] if m["name"] == message_name)
        for name, tag, type_ in additions:
            added = [f for f in message["fields"] if f["name"] == name]
            assert [(f["tag"], f["optional"], f["type"]) for f in added] == [(tag, "missing_ok", type_)]
            message["fields"].remove(added[0])
    removed_enums = {*drift.OWNER_ENUMS, "TransportPlacement"}
    removed_messages = set(drift.OWNER_MESSAGES)
    projected["enums"] = [e for e in projected["enums"] if e["name"] not in removed_enums]
    projected["messages"] = [m for m in projected["messages"] if m["name"] not in removed_messages]
    encoded = json.dumps(projected, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(encoded).hexdigest() == PRE_LOG_WIRE_SHA256
