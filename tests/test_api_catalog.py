"""Drift and classification tests for the prebuilt API catalog (``src/ips_mcp/api_catalog.json``)."""

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from build_api_catalog import build_catalog  # noqa: E402

SWAGGER_PATH = REPO_ROOT / "swagger.json"
CATALOG_PATH = REPO_ROOT / "src" / "ips_mcp" / "api_catalog.json"

AUTH_SSO_OPS = {
    "Auth_GetAuthenticationOptions",
    "Auth_Authenticate",
    "Auth_RefreshTokens",
    "Auth_CloneTokens",
    "Sso_GetKerberosAuthenticationOptions",
    "Sso_AuthenticateWithKerberos",
}

MULTIPART_OPS = {
    "Discussions_AddImage",
    "Files_AddObjectFile",
    "Files_UpdateObjectFile",
    "Files_UploadTempFile",
    "WFAttachments_AttachFile",
    "WFAttachments_CreateAttachFile",
}

MUTATION_VERBS = (
    "CheckOut",
    "CheckIn",
    "Delete",
    "Remove",
    "Create",
    "Update",
    "Set",
    "Save",
    "Start",
    "Cancel",
    "Import",
    "Add",
    "Clear",
    "Commit",
    "NextFileID",
)

# Audited read-POST allowlist: operations whose verb would trip the mutating-substring
# heuristic (e.g. "Settings" contains "Set") but are genuinely read-only.
READ_POST_ALLOWLIST = {
    "Bridge_DownloadTempFile",
    "Relations_ConsistFrom",
    "Relations_EntersInVersion",
    "Documents_GetSettings",
    "Documents_GetSettingsList",
    "Settings_GetViewPrintSettings",
    "DocumentEditor_GetTextModalSettingPreview",
    "Security_CheckUpdateObjectTypeLifecycleSchemeStepSecurityAccess",
}


def _load_catalog() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def _operations() -> dict:
    return _load_catalog()["operations"]


def test_catalog_matches_swagger_no_drift():
    built = build_catalog(SWAGGER_PATH)
    catalog = _load_catalog()
    assert built == catalog
    assert catalog["total_operations"] == 744
    assert len(catalog["operations"]) == 744


def test_synthetic_operation_ids_and_case_distinct_paths():
    ops = _operations()
    assert ops["Objects_CheckEdit"]["method"] == "GET"
    assert ops["Objects_CheckEdit"]["access"] == "read"
    assert ops["Objects_SetModifyContentDate"]["method"] == "POST"
    assert ops["Objects_SetModifyContentDate"]["access"] == "write"

    consist_paths = {ops[op_id]["path"] for op_id in ("Relations_ConsistFrom", "Relations_ExtendedConsistFrom")}
    assert consist_paths == {"/core/api/Relations/ConsistFrom", "/core/api/relations/consistFrom"}

    enters_paths = {ops[op_id]["path"] for op_id in ("Relations_EntersInVersion", "Relations_ExtendedEntersInVersion")}
    assert enters_paths == {"/core/api/Relations/EntersInVersion", "/core/api/relations/entersInVersion"}


def test_blocked_auth_sso_and_multipart():
    ops = _operations()
    for op_id in AUTH_SSO_OPS:
        assert ops[op_id]["access"] == "blocked", op_id
        assert ops[op_id]["block_reason"] == "auth_managed_by_server", op_id
    for op_id in MULTIPART_OPS:
        assert ops[op_id]["access"] == "blocked", op_id
        assert ops[op_id]["block_reason"] == "multipart_upload_not_supported", op_id


def test_no_mutations_classified_as_read():
    ops = _operations()
    for op_id, op in ops.items():
        if op["access"] != "read":
            continue
        assert op["method"] not in ("PUT", "DELETE", "PATCH"), op_id
        if op["method"] == "POST":
            verb = op_id.split("_", 1)[1] if "_" in op_id else op_id
            if op_id in READ_POST_ALLOWLIST:
                continue
            for mutation in MUTATION_VERBS:
                assert mutation.lower() not in verb.lower(), f"{op_id} has mutating verb {mutation}"
    for op_id in ("Objects_CheckOut", "Objects_CheckIn", "Files_GetNextFileID"):
        assert ops[op_id]["access"] == "write", op_id


def test_risk_labels_and_binary_flags():
    ops = _operations()
    assert ops["Files_DeleteObjectFile"]["access"] == "write"
    assert ops["Files_DeleteObjectFile"]["risk"] == "destructive"

    security_write = ops["Security_UpdateSystemSecurity"]
    assert security_write["access"] == "write"
    assert security_write["risk"] == "security"

    for op_id in (
        "Files_GetObjectFileByBlobId",
        "Files_GetObjectFileByName",
        "Bridge_DownloadTempFile",
        "Bridge_SaveToDisk",
        "Values_GetFile",
    ):
        assert ops[op_id]["binary_response"] is True, op_id


def test_catalog_size_and_compactness():
    assert CATALOG_PATH.exists()
    assert CATALOG_PATH.stat().st_size < 600_000
