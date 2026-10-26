# -*- coding: utf-8 -*-
"""pytest 公共夹具：使用独立的临时数据目录，避免污染正式数据。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

_TMP = tempfile.mkdtemp(prefix="logistics_test_")
os.environ["LOGI_DATA_DIR"] = _TMP

import pytest

from app import db, security  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def prepared_db():
    db.init_db()
    yield


@pytest.fixture()
def operator():
    """以物流运营身份登录。"""
    return security.login("op001", "123456")


@pytest.fixture()
def customer_service():
    return security.login("cs001", "123456")


@pytest.fixture()
def merchant():
    return security.login("mch001", "123456")
