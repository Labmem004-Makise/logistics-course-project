# -*- coding: utf-8 -*-
"""界面信号槽静态校验。

历史缺陷：异常处理页按钮「批量导入异常」连接到 `self.on_import`，
但该方法当时尚未写入源码，打包后启动即抛
`AttributeError: 'ExceptionPage' object has no attribute 'on_import'`。

本用例先用 AST 静态扫描 app/ui 下所有页面类，定位「注册回调」的位置
（make_button / add_button / partial / *.connect(...)），再在运行时用
hasattr 校验被连接的 `self.xxx` 确实存在，从而在打包前就能拦住
「信号连到一个不存在的方法」这类问题。
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

UI_DIR = Path(__file__).resolve().parent.parent / "app" / "ui"
UI_MODULES = sorted(UI_DIR.glob("*.py"))


def _self_attrs(node: ast.AST) -> set[str]:
    """收集表达式中所有 `self.xxx` 形式的属性名。"""
    found: set[str] = set()
    for sub in ast.walk(node):
        if (isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name)
                and sub.value.id == "self"):
            found.add(sub.attr)
    return found


def _class_members(cls: ast.ClassDef) -> tuple[set[str], set[str]]:
    """返回 (方法名集合, 属性名集合)。"""
    methods: set[str] = set()
    attrs: set[str] = set()
    for node in ast.walk(cls):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                attrs |= _self_attrs(target)
        elif isinstance(node, ast.AnnAssign):
            attrs |= _self_attrs(node.target)
    return methods, attrs


def _is_callback_call(call: ast.Call) -> bool:
    """判断该调用是否是「注册回调」的位置。

    - make_button / add_button / partial 等工厂函数
    - xxx.connect(...)  信号连接
    """
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in {"make_button", "add_button", "partial"}
    if isinstance(func, ast.Attribute):
        return func.attr == "connect"
    return False


def _collect_callbacks(tree: ast.AST) -> dict[str, set[str]]:
    """类名 -> 该类中作为回调引用的 self.xxx 名称集合。"""
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    module_known: set[str] = set()
    for cls in classes:
        methods, attrs = _class_members(cls)
        module_known |= methods | attrs

    result: dict[str, set[str]] = {}
    for cls in classes:
        known = module_known
        names: set[str] = set()
        for call in [n for n in ast.walk(cls) if isinstance(n, ast.Call)]:
            if not _is_callback_call(call):
                continue
            for arg in list(call.args) + [kw.value for kw in call.keywords]:
                for name in _self_attrs(arg):
                    if name not in known:
                        names.add(name)
        if names:
            result[cls.name] = names
    return result


def test_ui_modules_found():
    assert UI_MODULES, "未找到 app/ui 下的界面模块"


@pytest.mark.parametrize("path", UI_MODULES, ids=lambda p: p.name)
def test_no_missing_callback_attributes(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    callbacks = _collect_callbacks(tree)
    module = importlib.import_module(f"app.ui.{path.stem}")

    problems: list[str] = []
    for cls_name, names in callbacks.items():
        cls = getattr(module, cls_name, None)
        if cls is None:
            continue
        for name in sorted(names):
            if not hasattr(cls, name):
                problems.append(f"{path.name}:{cls_name} -> self.{name} 未定义")
    assert not problems, "存在未定义的方法/属性引用：\n" + "\n".join(problems)


def test_exception_page_has_import_action():
    """回归用例：异常处理页的「批量导入异常」按钮必须有对应方法。"""
    from app.ui.pages_flow import ExceptionPage
    assert callable(getattr(ExceptionPage, "on_import", None))
    assert callable(getattr(ExceptionPage, "_do_import", None))
