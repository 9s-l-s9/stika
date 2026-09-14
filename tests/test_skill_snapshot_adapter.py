from pathlib import Path

from stika.adapters.skill_snapshot import snapshot


def test_snapshot_reads_only_selected_skill_document(tmp_path: Path):
    (tmp_path / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\nBody\n")
    (tmp_path / "secret.txt").write_text("not included")
    output = snapshot({"skill_root": str(tmp_path)})
    assert "Body" in output
    assert "not included" not in output
