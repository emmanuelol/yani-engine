import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LINT_SCRIPT = REPO_ROOT / "scripts" / "lint_frontmatter.py"


def test_lint_frontmatter_passes_on_repo():
    assert LINT_SCRIPT.is_file()
    res = subprocess.run([sys.executable, str(LINT_SCRIPT)], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr


def test_lint_frontmatter_rejects_broken_yaml(tmp_path):
    bad = tmp_path / "SKILL.md"
    bad.write_text("---\nname: [unclosed\n---\nbody\n", encoding="utf-8")
    res = subprocess.run([sys.executable, str(LINT_SCRIPT), str(bad)], capture_output=True, text=True)
    assert res.returncode == 1
    assert "YAML" in res.stdout or "YAML" in res.stderr


def test_lint_frontmatter_rejects_skill_name_dir_mismatch(tmp_path):
    skill_dir = tmp_path / "my-skill"
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("---\nname: other-name\ndescription: valid desc\n---\nbody\n", encoding="utf-8")
    res = subprocess.run([sys.executable, str(LINT_SCRIPT), str(skill_md)], capture_output=True, text=True)
    assert res.returncode == 1
    assert "must match directory" in res.stdout or "must match directory" in res.stderr


def test_yani_skill_and_readme_document_durable_journal():
    skill_text = (REPO_ROOT / "skills" / "yani-skill" / "SKILL.md").read_text(encoding="utf-8")
    assert "No tienes registro persistente" not in skill_text
    assert "save_plan.py" in skill_text
    assert "resume_session.py" in skill_text
    assert "--pause" in skill_text
    assert "--force" in skill_text and "git_drift" in skill_text

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "yani pause" in readme_text
    assert "yani resume" in readme_text
    assert "--force" in readme_text
    assert ".yani/journal/" in readme_text
    assert "No `ANTHROPIC_API_KEY` is required" in readme_text


def test_lint_frontmatter_rejects_missing_instructions_for_non_exempt_skill(tmp_path):
    skill_dir = tmp_path / "custom-skill"
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("---\nname: custom-skill\ndescription: valid desc\n---\nbody\n", encoding="utf-8")
    res = subprocess.run([sys.executable, str(LINT_SCRIPT), str(skill_md)], capture_output=True, text=True)
    assert res.returncode == 1
    assert "INSTRUCTIONS.md" in res.stdout or "INSTRUCTIONS.md" in res.stderr


def test_lint_frontmatter_allows_standalone_exempt_skill(tmp_path):
    skill_dir = tmp_path / "yani-skill"
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("---\nname: yani-skill\ndescription: valid desc\n---\nbody\n", encoding="utf-8")
    res = subprocess.run([sys.executable, str(LINT_SCRIPT), str(skill_md)], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
