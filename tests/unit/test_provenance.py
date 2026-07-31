"""来源合规闸门（任务 4.1；Req 19.1、19.2）。"""

from __future__ import annotations

import json

from sim.core import logging_setup
from sim.preprocess.provenance import (
    ALLOWED_SOURCES,
    ProvenanceGate,
    ProvenanceMeta,
    check_provenance,
)


class TestWhitelist:
    def test_allowed_set_matches_the_design(self):
        assert ProvenanceGate.ALLOWED == {
            "CADA",
            "IntrA",
            "IXI",
            "synthetic",
            "user_declared_public",
        }

    def test_every_whitelisted_source_is_accepted(self):
        for source in ALLOWED_SOURCES:
            meta = ProvenanceMeta(source=source, declared_public=True, license="public-dataset")
            assert check_provenance(meta).is_ok, source

    def test_source_matching_is_case_insensitive(self):
        assert check_provenance(ProvenanceMeta(source=" cada ")).is_ok
        assert ProvenanceGate().canonical_source("intra") == "IntrA"

    def test_unknown_source_is_rejected(self):
        result = check_provenance(ProvenanceMeta(source="MyPrivateScan"))
        assert result.is_err
        assert result.error.code == "provenance_rejected"
        assert result.error.reason == "source_not_allowed"
        assert result.error.message.startswith("该模型来源不符合本系统的数据合规要求")

    def test_empty_source_is_rejected(self):
        result = ProvenanceGate().check_mapping({})
        assert result.is_err
        assert result.error.reason == "source_not_allowed"

    def test_user_declared_public_requires_the_declaration(self):
        result = check_provenance(ProvenanceMeta(source="user_declared_public"))
        assert result.is_err
        assert result.error.reason == "declaration_missing"


class TestClinicalMarkers:
    def test_hospital_marker_in_extra_field_is_rejected(self):
        result = ProvenanceGate().check_mapping(
            {"source": "CADA", "institution": "XX 医院神经外科"}
        )
        assert result.is_err
        assert result.error.reason == "clinical_marker"
        assert any(hit.startswith("hospital@") for hit in result.error.markers)

    def test_patient_id_key_is_rejected_even_when_value_is_empty(self):
        result = ProvenanceGate().check_mapping({"source": "IntrA", "patient_id": ""})
        assert result.is_err
        assert result.error.markers == ("patient_id@patient_id",)

    def test_phi_marker_in_notes_is_rejected(self):
        result = check_provenance(
            ProvenanceMeta(source="synthetic", notes="contains PHI, do not share")
        )
        assert result.is_err
        assert "phi@notes" in result.error.markers

    def test_nested_metadata_is_scanned(self):
        result = ProvenanceGate().check_mapping(
            {"source": "IXI", "acquisition": {"site": ["Central Hospital"]}}
        )
        assert result.is_err
        assert result.error.markers == ("hospital@acquisition.site[0]",)

    def test_declared_not_deidentified_is_rejected(self):
        result = ProvenanceGate().check_mapping({"source": "CADA", "deidentified": False})
        assert result.is_err
        assert result.error.reason == "clinical_marker"

    def test_unrelated_words_do_not_trip_the_phi_pattern(self):
        meta = ProvenanceMeta(
            source="synthetic",
            license="CC0",
            notes="morphing test asset from Philips-like phantom",
        )
        assert check_provenance(meta).is_ok


class TestMetaAndLogging:
    def test_from_mapping_keeps_unknown_fields_in_extra(self):
        meta = ProvenanceMeta.from_mapping(
            {"source": "CADA", "license": "public-dataset", "declared_public": True, "batch": 7}
        )
        assert meta.source == "CADA"
        assert meta.declared_public is True
        assert meta.extra == {"batch": 7}
        assert meta.as_dict()["batch"] == 7

    def test_rejection_writes_a_structured_log(self, tmp_log_dir):
        logger = logging_setup.get_logger("sim", str(tmp_log_dir))
        result = ProvenanceGate().check_mapping({"source": "hospital-export"}, logger=logger)
        assert result.is_err

        records = [
            json.loads(line)
            for line in open(logger.path_for(), encoding="utf-8").read().splitlines()
        ]
        assert [r["code"] for r in records] == ["provenance_rejected"]
        assert records[0]["severity"] == "error"
        assert records[0]["context"]["reason"] == "clinical_marker"
