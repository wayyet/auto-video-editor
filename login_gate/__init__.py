"""登录人工关卡（第14期）。

与 agent_gate 平行的独立子系统：
- session_supervisor.py：跨 interrupt/drive 重启存活的登录浏览器会话管理器；
- 后续 Phase 3/4 在此扩充 gate manifest / 状态校验。

本包不 import config 的副作用状态在模块导入期完成；调用方显式传参。
"""
