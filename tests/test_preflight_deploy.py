"""发布前自检 tools.preflight_deploy 的门禁口径（真实子进程跑 CLI，不 mock）。

返修第 1 轮后：preflight 只检查导出准入（APP_EXPORT_TOKEN）的可静态验证配置；
  - 非生产未配置令牌 -> exit 0、auth_mode=disabled、打印 warning；
  - 生产缺令牌 -> 非 0 退出（与 create_app 同一道启动闸门）；
  - 令牌非法 -> 非 0 退出；令牌值永不打印；
  - 旧 APP_EXPORT_OPERATOR_ID / ALLOW_UNCONFIGURED 不再读取：即便设了非法旧值也 exit 0。

隔离：每个用例都从一个剥掉全部 APP_* 的环境副本起跑，互不污染。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEST_TOKEN = "preflight-test-token-0123456789"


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


def test_non_production_without_token_passes_as_disabled():
    """无需任何操作人配置：非生产未配令牌 exit 0，但明示准入未启用。"""
    proc = _run_preflight()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = True" in proc.stdout
    assert "auth_mode = disabled" in proc.stdout
    assert "准入未启用" in proc.stdout
    assert "APP_EXPORT_TOKEN" in proc.stdout
    assert "identity_source = current_user_provider" in proc.stdout
    assert "operator_resolution = current_user" in proc.stdout
    assert "request.state.current_user" in proc.stdout
    assert "operator_id =" not in proc.stdout


def test_production_without_token_exits_nonzero():
    """生产缺 APP_EXPORT_TOKEN：非 0 退出（不允许裸导出接口上线）。"""
    proc = _run_preflight(APP_ENV="production")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = False" in proc.stdout
    assert "APP_EXPORT_TOKEN" in proc.stdout


def test_production_with_token_passes_and_never_prints_token():
    """生产配好令牌：exit 0、auth_mode=token；令牌值不出现在 stdout/stderr。"""
    proc = _run_preflight(APP_ENV="production", APP_EXPORT_TOKEN=TEST_TOKEN)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = True" in proc.stdout
    assert "auth_mode = token" in proc.stdout
    assert "export_token_configured = True" in proc.stdout
    assert TEST_TOKEN not in proc.stdout and TEST_TOKEN not in proc.stderr
    assert "secrets_printed = False" in proc.stdout


@pytest.mark.parametrize("bad", ["has space", "line\nbreak", "x" * 513])
def test_invalid_token_exits_nonzero(bad):
    proc = _run_preflight(APP_EXPORT_TOKEN=bad)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = False" in proc.stdout


def test_legacy_operator_env_is_ignored():
    """旧操作人变量（哪怕旧口径下非法）不再被 preflight 读取，不影响结果。"""
    proc = _run_preflight(
        APP_EXPORT_OPERATOR_ID="ops preflight",
        APP_EXPORT_OPERATOR_ALLOW_UNCONFIGURED="1",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PREFLIGHT_OK = True" in proc.stdout
    assert "ops preflight" not in proc.stdout
