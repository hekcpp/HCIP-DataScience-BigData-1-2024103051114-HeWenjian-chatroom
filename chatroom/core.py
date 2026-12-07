# -*- coding: utf-8 -*-
"""服务容器（懒加载单例）。

视图层只从这里拿「服务对象」，拿不到任何 Redis / MySQL 客户端（对应约束 A1）。
"""
from .services.persist import PersistService
from .services.realtime import RealtimeService

_rt = None
_ps = None


def rt() -> RealtimeService:
    global _rt
    if _rt is None:
        _rt = RealtimeService()
    return _rt


def ps() -> PersistService:
    global _ps
    if _ps is None:
        _ps = PersistService()
    return _ps
