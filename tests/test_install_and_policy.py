import os
import re
import subprocess
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"
SAFETY_TOML = REPO_ROOT / "policies" / "yani-safety.toml"


def test_install_sh_exits_zero_for_non_last_flag(tmp_path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = dict(os.environ, HOME=str(fake_home))
    res = subprocess.run(
        ["bash", str(INSTALL_SH), "--gemini-skill-only"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert (fake_home / ".gemini" / "skills" / "yani-skill" / "SKILL.md").is_file()


def test_yani_safety_toml_uses_literal_regex_and_blocks_force_push():
    raw = SAFETY_TOML.read_text(encoding="utf-8")
    assert "commandRegex = '^git\\s+push\\s+.*(--force|-f)(\\s|$)'" in raw

    data = tomllib.loads(raw)
    rules = data["rule"]
    force_rules = [r for r in rules if "commandRegex" in r]
    assert len(force_rules) == 1
    rx = force_rules[0]["commandRegex"]
    assert re.search(rx, "git push origin main --force")
    assert re.search(rx, "git push -f origin main")
    assert not re.search(rx, "git push origin main")
