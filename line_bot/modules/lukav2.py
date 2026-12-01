# -*- coding: utf-8 -*-
"""
Luka v2 module (Legacy compatibility wrapper)

ルカ2は標準の LukaModule (line_bot/modules/luka.py) に統合されました。
後方互換性のためにこのモジュールは残されており、LukaModule を再エクスポートします。
"""

from line_bot.modules.luka import LukaModule, LukaV2Module

__all__ = ["LukaModule", "LukaV2Module"]
