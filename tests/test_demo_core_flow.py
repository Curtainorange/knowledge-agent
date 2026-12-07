"""核心流程演示应在请求走错能力时立即指出原因。"""

import subprocess
import sys
from pathlib import Path


def test_weekly_plan_route_mismatch_fails_before_polling():
    # 演示脚本导入时会设置独立数据库，放在子进程里避免污染 pytest 夹具。
    probe = """
from unittest.mock import Mock, patch
from scripts import demo_core_flow as demo

client = Mock()
client.post.return_value.status_code = 200
client.post.return_value.json.return_value = {"capability": "chat", "decided_by": "model"}
with patch.object(demo, "_wait_card", side_effect=AssertionError("unexpected polling")):
    try:
        demo.step5_plan(client, {}, "conversation", timeout=0)
    except demo.DemoError as error:
        print(error)
"""
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", probe],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "周计划分流失败" in result.stdout
    assert "l4_plan" in result.stdout and "chat" in result.stdout
