"""M11 skills 完整性测试 (PRD §4.3 M11 / §9 step 5)。

防止 `skills/` 回退为仅 .gitkeep 占位：断言 5 个 SKILL.md 存在、含合法
frontmatter（name/description），且 /loop-start 命令入口已注册。
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

SKILL_NAMES = ["kickoff", "experiment", "reviewer", "memory", "reporting"]


def _frontmatter(text: str) -> dict:
    """提取文件开头的 YAML frontmatter；无 frontmatter 返回 {}。"""
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}
    try:
        return yaml.safe_load(text[4:end]) or {}
    except yaml.YAMLError:
        return {}


def _skill_path(name: str) -> Path:
    return ROOT / "skills" / name / "SKILL.md"


class TestSkillFiles:
    def test_all_five_skill_files_exist(self):
        for name in SKILL_NAMES:
            assert _skill_path(name).exists(), f"缺少 skills/{name}/SKILL.md（只有 .gitkeep？）"

    def test_each_skill_has_frontmatter(self):
        for name in SKILL_NAMES:
            meta = _frontmatter(_skill_path(name).read_text(encoding="utf-8"))
            assert meta.get("name"), f"{name}/SKILL.md 缺 frontmatter name"
            assert meta.get("description"), f"{name}/SKILL.md 缺 frontmatter description"

    def test_frontmatter_name_matches_directory(self):
        for name in SKILL_NAMES:
            meta = _frontmatter(_skill_path(name).read_text(encoding="utf-8"))
            assert meta.get("name") == name, f"frontmatter name 与目录不一致: {name}"

    def test_skill_body_has_core_sections(self):
        # PRD §4.3 M11: 每个 SKILL.md 必含 当前角色/必读/工具/禁止动作/输出 Schema/决策原则/停止条件
        required = ["角色", "禁止", "输出 Schema", "决策原则", "停止条件"]
        for name in SKILL_NAMES:
            text = _skill_path(name).read_text(encoding="utf-8")
            for sec in required:
                assert sec in text, f"{name}/SKILL.md 缺少核心章节: {sec}"


class TestLoopStartCommand:
    def test_loop_start_registered(self):
        p = ROOT / ".claude" / "commands" / "loop-start.md"
        assert p.exists(), "缺少 .claude/commands/loop-start.md（/loop-start 未注册）"

    def test_loop_start_invokes_kickoff_skill(self):
        p = ROOT / ".claude" / "commands" / "loop-start.md"
        text = p.read_text(encoding="utf-8")
        assert "skills/kickoff/SKILL.md" in text
        assert "research_goal.json" in text
        assert "research_state.json" in text

    def test_loop_start_has_frontmatter_description(self):
        p = ROOT / ".claude" / "commands" / "loop-start.md"
        meta = _frontmatter(p.read_text(encoding="utf-8"))
        assert meta.get("description"), "loop-start.md 缺 frontmatter description"
