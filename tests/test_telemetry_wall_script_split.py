"""wall_tick_ms / script_ms must not stay null: legacy FORGE_TEL lines map ms -> wall_tick_ms, the template emits both."""
from __future__ import annotations

import json

from bedrock_forge_2 import pack, telemetry_collector as tc

# Verbatim from ContentLog2026-12-17_12-09-29_1.txt (forge_sentinel 0.2.1, legacy forge_telemetry.js emitter).
REAL_LINE = '12:10:11[Scripting][warning]-FORGE_TEL {"v":1,"kind":"tick","tick":16010,"ms":49.97,"entities":32,"players":1}'
REAL_LINE_2 = '12:10:16[Scripting][warning]-FORGE_TEL {"v":1,"kind":"tick","tick":16110,"ms":50.12,"entities":32,"players":1}'


def test_real_legacy_line_now_reports_wall_tick_ms_and_leaves_script_ms_unknown():
    res = tc.ingest(REAL_LINE + "\n" + REAL_LINE_2 + "\n")
    assert res["dropped"] == 0 and len(res["frames"]) == 2
    f = res["frames"][0]
    assert f["ms"] == 49.97 and f["wall_tick_ms"] == 49.97 and "script_ms" not in f
    s = tc.summarize(res["frames"])
    assert s["wall_tick_ms"]["samples"] == 2 and s["wall_tick_ms"]["max"] == 50.12
    assert s["script_ms"] is None  # legacy emitter never measured it: null, not 0


def test_new_format_line_keeps_both_fields_and_summarises_them():
    line = 'FORGE_TEL {"v":1,"kind":"tick","tick":100,"ms":0.4,"wall_tick_ms":50.1,"script_ms":0.4,"entities":3,"players":1}'
    frames = tc.ingest(line)["frames"]
    assert frames[0]["wall_tick_ms"] == 50.1 and frames[0]["script_ms"] == 0.4
    s = tc.summarize(frames)
    assert s["wall_tick_ms"]["mean"] == 50.1 and s["script_ms"]["mean"] == 0.4


def test_template_emits_wall_tick_ms_and_script_ms_on_every_tick_sample():
    js = pack.telemetry_template()
    assert "wall_tick_ms: wall" in js and "script_ms: scriptMs" in js and 'kind: "tick"' in js


def test_sound_definitions_preflight_flags_missing_audio(tmp_path):
    from bedrock_forge_2 import preflight
    sd = tmp_path / "RP" / "sounds" / "sound_definitions.json"
    sd.parent.mkdir(parents=True, exist_ok=True)
    sd.write_text('{"format_version":"1.20.20","sound_definitions":{"forge.hit":{"sounds":["sounds/mob/missing"]}}}', encoding="utf-8")
    errs = preflight.check_sound_definitions(tmp_path)
    assert any("missing audio file" in e for e in errs)
