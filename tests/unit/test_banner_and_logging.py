"""启动横幅声明（Req 19.4）与结构化 JSONL 日志（任务 1.1）。"""

from __future__ import annotations

import json

from sim.core import banner, logging_setup


class TestBanner:
    def test_banner_contains_teaching_only_disclaimer(self):
        text = banner.build_banner()
        assert "仅供教学与研究" in text
        assert "不能替代真实临床训练与临床决策" in text
        assert banner.PRODUCT_NAME in text

    def test_banner_reports_effective_mode_and_input_source(self):
        text = banner.build_banner("vr", "vr_controller")
        assert "runtime_mode = vr" in text
        assert "input_source = vr_controller" in text

    def test_banner_lines_share_one_display_width(self):
        for requested in (0, 40, 72, 120):
            lines = banner.build_banner(width=requested).split("\n")
            widths = {_display_width(line) for line in lines}
            assert widths == {max(requested, 40)}

    def test_readme_repeats_the_disclaimer(self, repo_root):
        readme = (repo_root / "README.md").read_text(encoding="utf-8")
        assert banner.DISCLAIMER.rstrip("。") in readme


class TestJsonlLogger:
    def test_writes_one_json_object_per_line_with_required_fields(self, tmp_log_dir):
        logger = logging_setup.get_logger("sim", str(tmp_log_dir))
        logger.warning("tick_overrun", elapsed_s=0.041, target_dt_s=0.01667)
        logger.error("sqlite_write_failed", session_id="s-1", backup="backup/session-s-1.json")

        lines = [
            json.loads(line)
            for line in open(logger.path_for(), encoding="utf-8").read().splitlines()
        ]

        assert len(lines) == 2
        for record in lines:
            assert set(record) == {"ts", "code", "severity", "context"}
        assert lines[0]["code"] == "tick_overrun"
        assert lines[0]["severity"] == "warning"
        assert lines[0]["context"]["elapsed_s"] == 0.041
        assert lines[1]["context"]["session_id"] == "s-1"

    def test_file_name_carries_component_prefix_and_date(self, tmp_log_dir):
        logger = logging_setup.get_logger("client", str(tmp_log_dir))
        path = logger.path_for()
        assert path.endswith(".jsonl")
        assert "client-" in path

    def test_unknown_severity_is_rejected(self, tmp_log_dir):
        logger = logging_setup.get_logger("sim", str(tmp_log_dir))
        try:
            logger.log("tick_overrun", "fatal")
        except ValueError as err:
            assert "fatal" in str(err)
        else:  # pragma: no cover
            raise AssertionError("未知 severity 应被拒绝")

    def test_non_serializable_context_degrades_to_repr(self, tmp_log_dir):
        logger = logging_setup.get_logger("sim", str(tmp_log_dir))
        record = logger.info("solver_overload", extra=object(), nested={"faces": (1, 2, 3)})
        assert isinstance(record["context"]["extra"], str)
        assert record["context"]["nested"]["faces"] == [1, 2, 3]

    def test_same_component_and_dir_reuse_one_logger(self, tmp_log_dir):
        first = logging_setup.get_logger("sim", str(tmp_log_dir))
        second = logging_setup.get_logger("sim", str(tmp_log_dir))
        assert first is second


class TestConfigFile:
    def test_config_declares_desktop_defaults_and_all_required_sections(self, repo_root):
        raw = (repo_root / "config" / "simulator.yaml").read_text(encoding="utf-8")
        assert "runtime_mode: desktop" in raw
        assert "input_source: keyboard_mouse" in raw
        for section in ("bus:", "physics:", "assessment:", "haptics:", "mouse:",
                        "deadzone:", "dsa:", "bindings:"):
            assert section in raw


def _display_width(line: str) -> int:
    return sum(2 if banner._is_wide(ch) else 1 for ch in line)
