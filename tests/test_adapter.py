"""M10 ai_ilt adapter 测试 (PRD §6 M10)。"""

from pathlib import Path

from domain_adapters.ai_ilt.adapter import AIILTAdapter

FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]


def adapter(tmp_path) -> AIILTAdapter:
    return AIILTAdapter(FRAMEWORK_ROOT, domain_repo_root=tmp_path)


def test_build_train_command(tmp_path):
    a = adapter(tmp_path)
    cmd = a.build_train_command(model="dev/KAUNetILT.py", alias="KAUNetILT",
                                epochs=4, batch_size=4, njobs=4, pretrain=True)
    assert cmd[0] == "lithobench/train.py"
    assert "-m" in cmd and "dev/KAUNetILT.py" in cmd
    assert "-a" in cmd and "KAUNetILT" in cmd
    assert "-i" in cmd and "512" in cmd
    assert "-n" in cmd and "4" in cmd
    assert "-b" in cmd and "4" in cmd
    assert "-p" in cmd and "True" in cmd


def test_build_train_command_with_load(tmp_path):
    a = adapter(tmp_path)
    cmd = a.build_train_command(model="dev/KAUNetILT.py", alias="KAUNetILT", load="saved/net.pth")
    assert "-l" in cmd
    assert "saved/net.pth" in cmd


def test_build_test_command(tmp_path):
    a = adapter(tmp_path)
    cmd = a.build_test_command(model="dev/KAUNetILT.py", alias="KAUNetILT", shots=True, no_finetune=True)
    assert cmd[0] == "lithobench/test.py"
    assert "--shots" in cmd
    assert "--no-finetune" in cmd


def test_validate_config_accepts_whitelist(tmp_path):
    a = adapter(tmp_path)
    ok, errors = a.validate_config({"epochs": 8, "batch_size": 4, "lr": 0.001})
    assert ok is True
    assert errors == []


def test_validate_config_rejects_unknown_param(tmp_path):
    a = adapter(tmp_path)
    ok, errors = a.validate_config({"random_unknown": 1})
    assert ok is False
    assert any("random_unknown" in e for e in errors)


def test_validate_config_rejects_out_of_range(tmp_path):
    a = adapter(tmp_path)
    ok, errors = a.validate_config({"epochs": 5000})
    assert ok is False
    assert any("epochs" in e for e in errors)


def test_validate_config_rejects_wrong_type(tmp_path):
    a = adapter(tmp_path)
    ok, errors = a.validate_config({"pretrain": "yes"})
    assert ok is False


def test_list_model_variants(tmp_path):
    a = adapter(tmp_path)
    variants = a.list_model_variants()
    assert isinstance(variants, list)
    assert any(v["file"].startswith("dev/") for v in variants)
