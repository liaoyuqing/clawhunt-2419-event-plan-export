"""发布前自检 tools.preflight_deploy 的门禁口径（真实子进程跑 CLI，不 mock）。

口径（r56）：preflight 必须执行与 create_app **同一道**启动闸门——
  - 任何 APP_ENV 缺 APP_EXPORT_OPERATOR_ID -> 非 0 退出、PREFLIGHT_OK = False；
  - 只有显式置 APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED=1 才放行 unconfigured，
    此时 operator_resolution = fallback_default 并打印「服务化部署禁止」warning；
  - 显式配置操作人 -> exit 0、operator_resolution = env；
  - 非法取值 -> 非 0 退出（与启动期 read_export_operator_id 同一套校验）。

隔离：每个用例都从一个剥掉全部 APP_* 的环境副本起跑，互不污染。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _run_preflight(**extra_env: str) -> subprocess.CompletedProcess:
    """剥掉全部 APP_* 后按用例注入，跑真实 preflight 子进程。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "tools.preflight_deploy"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=300,
    )


def test_missing_operator_every_env_exits_nonzero():
    """未配置操作人且未置逃生开关：exit 2、PREFLIGHT_OK = False、reason 点名变量。"""
    proc = _run_preflight()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = False" in proc.stdout
    assert "APP_EXPORT_OPERATOR_ID" in proc.stdout
    assert "APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED" in proc.stdout


def test_missing_operator_with_production_env_still_exits():
    """APP_ENV=production 未配置同样拦（不因为环境名变化而放行）。"""
    proc = _run_preflight(APP_ENV="production")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = False" in proc.stdout


def test_allow_unconfigured_switch_passes_with_warning():
    """显式置本地逃生开关：exit 0、resolution=fallback_default、打印禁止服务化部署的 warning。"""
    proc = _run_preflight(APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = True" in proc.stdout
    assert "operator_id = unconfigured" in proc.stdout
    assert "operator_resolution = fallback_default" in proc.stdout
    assert "服务化部署禁止设置" in proc.stdout


def test_explicit_operator_passes_as_env_resolution():
    """显式配置操作人：exit 0、resolution=env，不打印逃生开关 warning。"""
    proc = _run_preflight(APP_EXPORT_OPERATOR_ID="ops-preflight-01")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = True" in proc.stdout
    assert "operator_id = ops-preflight-01" in proc.stdout
    assert "operator_resolution = env" in proc.stdout
    assert "服务化部署禁止设置" not in proc.stdout


@pytest.mark.parametrize("bad", ["ops preflight", "ops/preflight", "前缀-ops"])
def test_invalid_operator_exits_nonzero(bad):
    """非法操作人（空白/斜杠/中文）与启动期同一套校验：exit 2。"""
    proc = _run_preflight(APP_EXPORT_OPERATOR_ID=bad)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = False" in proc.stdout


def test_production_without_token_exits_nonzero():
    """生产已配操作人但缺 APP_EXPORT_TOKEN：仍非 0 退出（不允许裸导出接口上线）。"""
    proc = _run_preflight(APP_ENV="production", APP_EXPORT_OPERATOR_ID="ops-preflight-01")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = False" in proc.stdout
    assert "APP_EXPORT_TOKEN" in proc.stdout
