# -*- coding: utf-8 -*-
"""跨境电商物流轨迹跟踪与异常诊断桌面端。

模块划分：
- config      全局配置与角色权限矩阵
- db          SQLite 数据访问层（建表、事务、幂等写入）
- security    登录、RBAC、审计日志、幂等控制、业务异常
- rules       异常规则引擎、时效（按节点）计算、话术模板渲染
- adapters    多源轨迹适配器（模拟源 / HTTP 源 / 合并去重）
- services    6 张核心表的业务服务与流程动作
- stats       pandas 统计分析、Excel 导出、打印报表
- workers     线程池拉取 / 进程池分析 / QThread 调度与队列缓存
- performance 性能压测（1000 单 2 分钟、异常 10 秒标记）
- ui          PyQt6 界面层
"""

__version__ = "1.0.0"
